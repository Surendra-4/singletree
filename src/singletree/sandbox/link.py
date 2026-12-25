"""Host side of the guest protocol: every `Sandbox` method is one run of the guest program.

The host never opens a workspace path on the model's behalf. It sends the path to the guest,
which resolves it next to the workspace, and it treats everything that comes back as untrusted
text: bounded in size, checked for shape, and never used as a host path.
"""

from __future__ import annotations

import contextlib
import json
import logging
from abc import ABC, abstractmethod
from collections.abc import Iterator, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from importlib import resources

from pydantic import JsonValue, TypeAdapter, ValidationError

from singletree.protocols import DirEntry, ExecResult, SandboxError, SandboxUnavailable
from singletree.sandbox import subproc

logger = logging.getLogger(__name__)

_GUEST_SOURCE = (
    resources.files("singletree.sandbox").joinpath("guest.py").read_text(encoding="utf-8")
)
GUEST_ARGS = ("-I", "-S", "-c", _GUEST_SOURCE)  # python options; the workspace root follows

_FILE_WAIT_S = 30.0  # deadline of one file operation
_EXEC_GRACE_S = 15.0  # a command's own timeout plus this is when the host stops waiting
_HEADER_ROOM = 4096
_LISTING_ROOM = 16 * 1024 * 1024
_ESCAPED = 6  # the most bytes one output byte can take inside a JSON string

_REPLY = TypeAdapter(dict[str, JsonValue])
_ENTRIES = TypeAdapter(list[DirEntry])


class GuestLost(SandboxUnavailable):
    """The guest started on an operation and ended without a reply."""

    def __init__(self, detail: str) -> None:
        super().__init__(f"The sandbox gave no answer: {detail}")


class GuestSandbox(ABC):
    """A `Sandbox` whose operations run in the guest. Drivers say how the guest is started."""

    def __init__(self, *, reap: bool) -> None:
        self._reap = reap  # kill a command's leftover processes as soon as its shell exits

    @abstractmethod
    def _argv(self) -> Sequence[str]:
        """The command line that starts the guest on this sandbox's workspace."""

    def _env(self) -> Mapping[str, str] | None:
        """The guest's environment; None inherits the harness's."""
        return None

    def _ready(self) -> AbstractAsyncContextManager[None]:
        """Entered before every guest run and left when that run is over: make the place the
        guest runs in ready, and keep it for as long. Raises SandboxBusy when there is no
        room for it now."""
        return contextlib.nullcontext()

    async def _abandon(self) -> None:  # noqa: B027 - a hook with a default, not abstract
        """The guest had to be killed: end whatever it may have left running."""

    async def _recover(self, run: subproc.Completed) -> bool:
        """Deal with a guest run that gave no reply.

        Returns True when the guest never started, so that repeating even a command is safe.
        """
        return False

    async def exec(
        self, command: str, *, timeout_s: float, max_output_chars: int = 65_536
    ) -> ExecResult:
        """Run a command. A command the guest saw end, time out or die by a signal is a result.

        A guest that ends without a reply, or gives none after the command's own timeout, raises
        `GuestLost`: how the command ended is unknown, and a made-up result would tell the
        model that its command failed when the sandbox did.
        """
        request: dict[str, JsonValue] = {
            "op": "exec",
            "command": command,
            "timeout_s": timeout_s,
            "max_output": max_output_chars,
            "reap": self._reap,
        }
        reply, _ = await self._ask(
            request,
            wait_s=timeout_s + _EXEC_GRACE_S,
            reply_limit=2 * _ESCAPED * max_output_chars + _HEADER_ROOM,
            repeatable=False,
        )
        with _well_formed():
            return ExecResult.model_validate({k: v for k, v in reply.items() if k != "ok"})

    async def read_file(self, path: str, *, max_bytes: int = 1_000_000) -> bytes:
        request: dict[str, JsonValue] = {"op": "read", "path": path, "max_bytes": max_bytes}
        _, body = await self._ask(request, reply_limit=max_bytes + _HEADER_ROOM)
        return body[:max_bytes]

    async def write_file(self, path: str, data: bytes) -> None:
        await self._ask({"op": "write", "path": path}, data)

    async def stat(self, path: str) -> DirEntry | None:
        reply, _ = await self._ask({"op": "stat", "path": path})
        entry = reply.get("entry")
        with _well_formed():
            return None if entry is None else DirEntry.model_validate(entry)

    async def walk(self, path: str = ".", *, max_entries: int = 2000) -> list[DirEntry]:
        request: dict[str, JsonValue] = {"op": "walk", "path": path, "max_entries": max_entries}
        reply, _ = await self._ask(request, reply_limit=_LISTING_ROOM)
        if reply.get("unreadable"):
            logger.warning(
                "directories could not be read and are listed without their contents",
                extra={"path": path, "directories": reply["unreadable"]},
            )
        with _well_formed():
            return _ENTRIES.validate_python(reply.get("entries"))

    async def _ask(
        self,
        request: dict[str, JsonValue],
        payload: bytes = b"",
        *,
        wait_s: float = _FILE_WAIT_S,
        reply_limit: int = _HEADER_ROOM,
        repeatable: bool = True,
    ) -> tuple[dict[str, JsonValue], bytes]:
        """Run the guest on one request and return its reply line and the bytes after it.

        Raises SandboxError for a refusal and GuestLost when the guest died or went silent. An
        operation that is not `repeatable` is tried again only if the guest never started.
        """
        header = json.dumps({**request, "size": len(payload)}).encode()
        # A reply may quote the request's path, so a long path must not look like a flood.
        room = reply_limit + 2 * _ESCAPED * len(header)
        for _ in range(2):
            async with self._ready():
                try:
                    run = await subproc.run(
                        self._argv(),
                        stdin=header + b"\n" + payload,
                        timeout_s=wait_s,
                        stdout_limit=room,
                        env=self._env(),
                        on_kill=self._abandon,
                    )
                except TimeoutError:
                    logger.warning(
                        "sandbox guest gave no reply in time",
                        extra={"op": request["op"], "wait_s": wait_s},
                    )
                    raise GuestLost(f"nothing within {wait_s:.0f} s") from None
            answer = _decode(run)
            if answer is not None:
                reply, body = answer
                if reply["ok"] is not True:
                    raise SandboxError(str(reply.get("error")))
                return reply, body
            never_started = await self._recover(run)
            if not (never_started or repeatable):
                break
        detail = run.stderr.decode("utf-8", "replace").strip()[-500:]
        if never_started:
            raise SandboxUnavailable(f"The sandbox could not be started: {detail}")
        logger.warning(
            "sandbox guest gave no reply",
            extra={"op": request["op"], "returncode": run.returncode, "detail": detail},
        )
        raise GuestLost(detail or f"the guest exited with code {run.returncode}")


def _decode(run: subproc.Completed) -> tuple[dict[str, JsonValue], bytes] | None:
    """The reply of a guest run, or None when it did not end with one."""
    line, newline, body = run.stdout.partition(b"\n")
    if run.returncode != 0 or run.overflowed or not newline:
        return None
    try:
        reply = _REPLY.validate_json(line)
    except ValidationError:
        return None
    return (reply, body) if isinstance(reply.get("ok"), bool) else None


@contextlib.contextmanager
def _well_formed() -> Iterator[None]:
    """Report a reply of the wrong shape as a sandbox fault, not as a bug in the caller."""
    try:
        yield
    except ValidationError as error:
        raise SandboxUnavailable(f"The sandbox sent a malformed reply: {error}") from None
