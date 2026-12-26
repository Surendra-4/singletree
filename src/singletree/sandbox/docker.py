"""The `docker` driver: one hardened container per session, driven through the docker CLI.

A container holds nothing but its session's workspace. It is created on first use, stopped
after `idle_stop_s` without use, started again on the next use, and removed by `destroy`. Its
name is `st-<session id>`, so any server process on the host finds the same container.

Whether a container is idle is read from a marker file per session, whose modification time is
its last use. Every process touches it, so a container another process is still using is not
stopped.

At most `max_running` containers run at once. One more is started only after the one unused
longest, in which nothing runs, has been stopped; when something runs in every one of them,
the session that needs a container is refused with SandboxBusy.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import hashlib
import json
import logging
import os
import secrets
import time
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import AbstractAsyncContextManager
from pathlib import Path

from singletree.config import SandboxConfig
from singletree.protocols import Sandbox, SandboxBusy, SandboxError, SandboxUnavailable
from singletree.sandbox import subproc
from singletree.sandbox.guest import MOUNT
from singletree.sandbox.link import GUEST_ARGS, GuestLost, GuestSandbox
from singletree.sandbox.snapshots import remove_tree
from singletree.sandbox.workspaces import COMMAND_ENV, WorkspaceProvider, is_session_id

logger = logging.getLogger(__name__)

_NAME_PREFIX = "st-"
_ROOT_LABEL = "singletree.root"
_SPEC_LABEL = "singletree.spec"
_CLI_WAIT_S = 60.0
_GONE = (b"is not running", b"No such container")  # how the daemon says there is nothing to act on
_BEING_REMOVED = b"is already in progress"  # and that somebody else has asked it to remove this
_REMOVAL_WAIT_S = 0.2  # between two looks at a container that somebody else is removing
_REMOVAL_LOOKS = 100

# Prints what the self-test checks, one `name=value` per line.
_PROBE = r"""
echo "uid=$(id -u)"
echo "interfaces=$(ls /sys/class/net | tr '\n' ' ')"
while read -r _ target _ options _; do
  [ "$target" = / ] && echo "root_options=$options"
done < /proc/mounts
echo "pids_max=$(cat /sys/fs/cgroup/pids.max 2>/dev/null || cat /sys/fs/cgroup/pids/pids.max)"
echo "memory_max=$(cat /sys/fs/cgroup/memory.max 2>/dev/null \
  || cat /sys/fs/cgroup/memory/memory.limit_in_bytes)"
sed -n 's/^\(CapEff\|NoNewPrivs\):[[:space:]]*/\1=/p' /proc/self/status
"""


async def _docker(*args: str) -> subproc.Completed:
    try:
        return await subproc.run(("docker", *args), timeout_s=_CLI_WAIT_S, stdout_limit=1 << 20)
    except FileNotFoundError:
        raise SandboxUnavailable("The docker command was not found on this host.") from None
    except TimeoutError:
        raise SandboxUnavailable(
            f"docker {args[0]} did not finish within {_CLI_WAIT_S:.0f} s."
        ) from None


def _failure(run: subproc.Completed, doing: str) -> SandboxUnavailable:
    detail = run.stderr.decode("utf-8", "replace").strip()
    return SandboxUnavailable(f"Docker could not {doing}: {detail}")


def _is_gone(run: subproc.Completed) -> bool:
    return run.returncode != 0 and any(marker in run.stderr for marker in _GONE)


def _require(run: subproc.Completed, doing: str) -> None:
    """Raise unless the command worked or what it acts on was already gone."""
    if run.returncode != 0 and not _is_gone(run):
        raise _failure(run, doing)


async def _remove(name: str, doing: str) -> None:
    """Remove a container, and return once it is gone. Another process may be removing it too."""
    for _ in range(_REMOVAL_LOOKS):
        removed = await _docker("rm", "--force", name)
        if _BEING_REMOVED not in removed.stderr:
            _require(removed, doing)
            return
        await asyncio.sleep(_REMOVAL_WAIT_S)
    raise _failure(removed, doing)


def _touch(marker: Path, when: float) -> None:
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.touch()
    os.utime(marker, (when, when))


def _last_use(marker: Path) -> float:
    """When the marker was last touched; 0 (long ago) when no process ever touched it."""
    try:
        return marker.stat().st_mtime
    except FileNotFoundError:
        return 0.0


def _always_room(name: str) -> AbstractAsyncContextManager[None]:
    """For a container that is not counted among the running ones: the self-test's."""
    return contextlib.nullcontext()


class DockerSandbox(GuestSandbox):
    def __init__(
        self,
        config: SandboxConfig,
        name: str,
        workspace: Path,
        labels: Sequence[str],
        used: Callable[[], None],
        room_for: Callable[[str], AbstractAsyncContextManager[None]] = _always_room,
    ) -> None:
        # Stray processes stay inside the container's limits and end when it stops.
        super().__init__(reap=False)
        self.name = name
        self.guests = 0  # guest runs of this process that are under way or about to start
        self._used = used
        self._room_for = room_for  # entered around bringing the container up; may refuse
        self._start_under_way: asyncio.Task[None] | None = None
        self._up = False
        self._retired = False
        hardening = (
            *("--network", config.network),
            *("--cap-drop", "ALL"),
            *("--security-opt", "no-new-privileges"),
            "--read-only",
            # /tmp is the only writable place besides the workspace. It counts against the
            # memory limit, so the size keeps a full /tmp from getting the container killed.
            "--tmpfs",
            f"/tmp:rw,exec,nosuid,nodev,size={config.memory_mb // 2}m",  # noqa: S108 - inside the container
            *("--memory", f"{config.memory_mb}m"),
            *("--memory-swap", f"{config.memory_mb}m"),
            *("--cpus", str(config.cpus)),
            *("--pids-limit", str(config.pids)),
            # The harness's own ids, so the files a command writes stay readable to it.
            *("--user", f"{os.getuid()}:{os.getgid()}"),
            *("--mount", f"type=bind,source={workspace},target={MOUNT}"),
            *("--workdir", MOUNT),
            *("--env", "HOME=/tmp"),
            *(arg for name, value in COMMAND_ENV.items() for arg in ("--env", f"{name}={value}")),
            "--init",  # reaps the orphans a killed command leaves, which would use up the pid limit
            *("--pull", "never"),
            config.image,
        )
        self._spec = hashlib.sha256(json.dumps(hardening).encode()).hexdigest()[:16]
        label_args = [
            arg for label in (*labels, f"{_SPEC_LABEL}={self._spec}") for arg in ("--label", label)
        ]
        self._create = (
            "run",
            "--detach",
            "--name",
            name,
            *label_args,
            *hardening,
            "sleep",
            "infinity",
        )

    def mark_stopped(self) -> None:
        self._up = False

    def _argv(self) -> Sequence[str]:
        return ("docker", "exec", "--interactive", self.name, "python3", *GUEST_ARGS, MOUNT)

    @contextlib.asynccontextmanager
    async def _ready(self) -> AsyncIterator[None]:
        self.guests += 1  # from here on this is not a container to stop for another's sake
        try:
            await self._ensure_up()
            yield
        finally:
            self.guests -= 1

    async def _ensure_up(self) -> None:
        await asyncio.to_thread(self._used)
        if self._retired:
            raise SandboxUnavailable(f"The sandbox {self.name} has been removed.")
        if self._up:
            return
        if self._start_under_way is None:
            self._start_under_way = asyncio.create_task(self._bring_up())
            self._start_under_way.add_done_callback(_seen)
        # The daemon may go on with what a command that is cut off had asked for. So a start
        # goes on to its end when the caller is cancelled, and `retire` can wait for that.
        await asyncio.shield(self._start_under_way)

    async def _bring_up(self) -> None:
        try:
            await self._start()
            self._up = True
        finally:
            self._start_under_way = None

    async def retire(self) -> None:
        """From when this returns, nothing done with this object brings the container up."""
        self._retired = True
        if self._start_under_way is not None:
            await asyncio.wait({self._start_under_way})

    async def _start(self) -> None:
        """Bring the container up, whatever state this or another process left it in."""
        for _ in range(3):
            state = await _docker(
                "inspect",
                "--format",
                f'{{{{.State.Running}}}} {{{{index .Config.Labels "{_SPEC_LABEL}"}}}}',
                self.name,
            )
            if state.returncode != 0:
                async with self._room_for(self.name):
                    created = await _docker(*self._create)
                if created.returncode == 0:
                    return
                if b"is already in use" in created.stderr:
                    continue  # another process created it in the meantime
                raise _failure(created, f"create the sandbox container {self.name}")
            running, _, spec = state.stdout.decode().strip().partition(" ")
            if spec != self._spec:
                # Made with other limits or another image: never reuse it as it is.
                await _remove(self.name, f"remove the outdated sandbox container {self.name}")
                continue
            if running != "true":
                async with self._room_for(self.name):
                    started = await _docker("start", self.name)
                if started.returncode != 0:
                    raise _failure(started, f"start the sandbox container {self.name}")
            return
        raise SandboxUnavailable(f"The sandbox container {self.name} keeps changing under us.")

    async def _abandon(self) -> None:
        """Kill the container: what runs in it is unknown now. The next use starts it clean."""
        self._up = False
        _require(await _docker("kill", self.name), f"kill the sandbox container {self.name}")

    async def _recover(self, run: subproc.Completed) -> bool:
        if _is_gone(run):
            self._up = False  # stopped or removed since the last use; nothing was run
            return True
        await self._abandon()
        return False


def _seen(start: asyncio.Task[None]) -> None:
    """Whoever still waits for a start is told how it ended. Nobody else has to be."""
    if not start.cancelled():
        start.exception()


class DockerSandboxProvider(WorkspaceProvider):
    def __init__(self, config: SandboxConfig, *, clock: Callable[[], float] = time.time) -> None:
        super().__init__(config)
        self._config = config
        self._clock = clock
        self._sandboxes: dict[str, DockerSandbox] = {}
        self._reaper: asyncio.Task[None] | None = None
        self._admitting = asyncio.Lock()  # one container at a time is found room
        self._coming_up: set[str] = set()  # containers this process is starting right now

    async def selftest(self) -> None:
        """Prove in a throwaway container that the limits this driver asks for really hold."""
        image = await _docker("image", "inspect", "--format", "{{.Id}}", self._config.image)
        if image.returncode != 0:
            raise SandboxUnavailable(
                f"The sandbox image {self._config.image} cannot be used: "
                f"{image.stderr.decode('utf-8', 'replace').strip()}. If it is missing, build it: "
                f"docker build -t {self._config.image} -f deploy/sandbox.Dockerfile deploy"
            )
        token = secrets.token_hex(4)
        workspace = self._root / f".selftest-{token}"
        await asyncio.to_thread(workspace.mkdir, mode=0o700, parents=True)
        sandbox = DockerSandbox(
            self._config, f"{_NAME_PREFIX}selftest-{token}", workspace, (), lambda: None
        )
        try:
            problems = await self._problems(sandbox, workspace)
        except SandboxError as refusal:
            problems = [f"the sandbox refused a harmless operation ({refusal})"]
        finally:
            removed = await _docker("rm", "--force", sandbox.name)
            if removed.returncode != 0 and not _is_gone(removed):
                # Not a reason to refuse to start, but the container is left behind.
                logger.warning("%s", _failure(removed, f"remove the container {sandbox.name}"))
            await asyncio.to_thread(remove_tree, workspace)
        if problems:
            raise SandboxUnavailable(
                "The docker sandbox failed its self-test: " + "; ".join(problems) + "."
            )

    async def _problems(self, sandbox: DockerSandbox, workspace: Path) -> list[str]:
        try:
            probe = await sandbox.exec(_PROBE, timeout_s=30)
            why = None if probe.exit_code == 0 else probe.stderr.strip()
        except GuestLost as lost:
            why = str(lost)
        if why is not None:
            return [
                "a command could not run in the container, which needs a POSIX shell and "
                f"python3 in the image ({why})"
            ]
        facts = dict(line.split("=", 1) for line in probe.stdout.splitlines() if "=" in line)
        uid = str(os.getuid())
        checks = [
            (uid != "0", "the harness runs as root, and so would every sandboxed command"),
            (facts.get("uid") == uid, f"commands run as uid {facts.get('uid')}, not {uid}"),
            (
                self._config.network != "none" or facts.get("interfaces", "").split() == ["lo"],
                f"the container has network interfaces ({facts.get('interfaces', '').strip()})",
            ),
            (
                "ro" in facts.get("root_options", "").split(","),
                "the container's root filesystem is writable",
            ),
            (
                facts.get("pids_max") == str(self._config.pids),
                f"the pid limit is {facts.get('pids_max')}, not {self._config.pids}",
            ),
            (
                facts.get("memory_max") == str(self._config.memory_mb * 1024 * 1024),
                f"the memory limit is {facts.get('memory_max')} bytes, "
                f"not {self._config.memory_mb} MiB",
            ),
            (facts.get("CapEff", "unknown").strip("0") == "", "commands keep Linux capabilities"),
            (facts.get("NoNewPrivs") == "1", "commands can gain privileges"),
        ]
        problems = [problem for holds, problem in checks if not holds]
        await sandbox.write_file("probe", b"written in the container")
        try:
            seen = await asyncio.to_thread((workspace / "probe").read_bytes)
        except OSError as error:
            problems.append(
                f"files written in the container cannot be read by the harness ({error})"
            )
        else:
            if seen != b"written in the container":
                problems.append("a file written in the container reads differently on the host")
        return problems

    async def get(self, session_id: str, tenant_id: str) -> Sandbox:
        sandbox = self._sandboxes.get(session_id)
        if sandbox is None:
            workspace = await self._open_workspace(session_id)
            marker = self._marker(session_id)
            labels = (
                f"{_ROOT_LABEL}={self._root}",
                f"singletree.session={session_id}",
                f"singletree.tenant={tenant_id}",
            )
            sandbox = self._sandboxes.setdefault(
                session_id,
                DockerSandbox(
                    self._config,
                    _NAME_PREFIX + session_id,
                    workspace,
                    labels,
                    lambda: _touch(marker, self._clock()),
                    self._room_for,
                ),
            )
        if self._reaper is None:
            # In a context of its own: this outlives the request that happens to start it, and
            # must not log under that request's id.
            self._reaper = asyncio.create_task(
                self._stop_idle_forever(), context=contextvars.Context()
            )
        return sandbox

    async def stop_idle(self) -> None:
        """Stop this root's running containers that no process has used for `idle_stop_s`.

        It goes by the daemon's list, not by what this process started, so containers left
        behind by a crashed server are stopped too.
        """
        now = self._clock()
        idle = []
        for name in await self._running():
            last_use = await asyncio.to_thread(_last_use, self._marker_of(name))
            if now - last_use >= self._config.idle_stop_s:
                idle.append(name)
        await self._stop_unless_busy(idle)

    async def stop_all(self) -> None:
        """Stop every running container of this root, whatever runs in it."""
        await self._stop(await self._running())

    async def destroy(self, session_id: str) -> None:
        marker = self._marker(session_id)
        sandbox = self._sandboxes.pop(session_id, None)
        if sandbox is not None:
            await sandbox.retire()
        await _remove(_NAME_PREFIX + session_id, f"remove the sandbox container of {session_id}")
        await self._delete_files(session_id)
        await asyncio.to_thread(marker.unlink, missing_ok=True)

    async def running(self) -> int:
        return len(await self._running())

    async def close(self) -> None:
        """Stop the containers this process used, except those another process is running in."""
        if self._reaper is not None:
            self._reaper.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._reaper
            self._reaper = None
        names = [sandbox.name for sandbox in self._sandboxes.values()]
        self._sandboxes.clear()
        try:
            await self._stop_unless_busy(names)
        except SandboxUnavailable:
            logger.warning("could not stop sandbox containers at shutdown", exc_info=True)

    def _marker(self, session_id: str) -> Path:
        return self._root / ".idle" / self._workspace(session_id).name

    def _marker_of(self, name: str) -> Path:
        return self._marker(name.removeprefix(_NAME_PREFIX))

    async def _running(self) -> list[str]:
        """The names of this root's session containers that the daemon has running."""
        listed = await _docker(
            "ps", "--filter", f"label={_ROOT_LABEL}={self._root}", "--format", "{{.Names}}"
        )
        if listed.returncode != 0:
            raise _failure(listed, "list the sandbox containers")
        # A container can carry our label and not be one of ours: its name tells.
        return [
            name
            for name in listed.stdout.decode().split()
            if is_session_id(name.removeprefix(_NAME_PREFIX))
        ]

    @contextlib.asynccontextmanager
    async def _room_for(self, name: str) -> AsyncIterator[None]:
        """Held while container `name` is created or started, once it is known that it may run.

        The running containers are counted from the daemon's list, with those this process
        is starting at this moment. So the limit holds over all server processes of the host
        together, except that two of them starting a container in the same instant can each
        take the last place.
        """
        async with self._admitting:
            await self._make_room(name)
            self._coming_up.add(name)
        try:
            yield
        finally:
            self._coming_up.discard(name)

    async def _make_room(self, name: str) -> None:
        """Stop as many containers as are in the way of one more, those unused longest
        first, or raise SandboxBusy and stop none when too few of them are at rest.

        A container is passed over while this process has a guest run in it or is starting
        it, and while a command of any process runs in it.
        """
        running = [other for other in await self._running() if other != name]
        coming = self._coming_up - {name, *running}
        in_the_way = len(running) + len(coming) + 1 - self._config.max_running
        if in_the_way <= 0:
            return
        ours = {sandbox.name for sandbox in self._sandboxes.values() if sandbox.guests}
        ours |= self._coming_up
        unused = [other for other in running if other not in ours]
        resting = await self._resting(await asyncio.to_thread(self._longest_unused_first, unused))
        if len(resting) < in_the_way:
            raise SandboxBusy
        await self._stop(resting[:in_the_way])

    def _longest_unused_first(self, names: Sequence[str]) -> list[str]:
        return sorted(names, key=lambda name: _last_use(self._marker_of(name)))

    async def _stop_unless_busy(self, names: Sequence[str]) -> None:
        """Stop the named containers in which no command is running at this moment."""
        await self._stop(await self._resting(names))

    async def _resting(self, names: Sequence[str]) -> list[str]:
        """Those of the named containers in which no command runs at this moment, in the
        order given."""
        if not names:
            return []
        inspected = await _docker("inspect", "--format", "{{.Name}} {{len .ExecIDs}}", *names)
        # A container removed since it was listed is no failure: the others are still reported.
        _require(inspected, "inspect the sandbox containers")
        at_rest = {
            name.removeprefix("/")
            for name, _, commands in (
                line.partition(" ") for line in inspected.stdout.decode().splitlines()
            )
            if commands == "0"
        }
        return [name for name in names if name in at_rest]

    async def _stop(self, names: Sequence[str]) -> None:
        if not names:
            return
        _require(await _docker("stop", "-t", "1", *names), "stop idle sandbox containers")
        for name in names:
            sandbox = self._sandboxes.get(name.removeprefix(_NAME_PREFIX))
            if sandbox is not None:
                sandbox.mark_stopped()

    async def _stop_idle_forever(self) -> None:
        interval = max(1.0, min(self._config.idle_stop_s / 4, 30.0))
        while True:
            await asyncio.sleep(interval)
            try:
                await self.stop_idle()
            except SandboxUnavailable:
                logger.warning("could not stop idle sandbox containers", exc_info=True)
