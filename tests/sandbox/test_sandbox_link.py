"""The host treats what a guest sends back as untrusted: a reply must be a reply."""

from __future__ import annotations

from collections.abc import Sequence

import pytest

from singletree.protocols import SandboxUnavailable
from singletree.sandbox.link import GuestSandbox


class ShellGuest(GuestSandbox):
    """A sandbox whose guest is one shell line, to play a guest that misbehaves."""

    def __init__(self, script: str) -> None:
        super().__init__(reap=False)
        self._script = script

    def _argv(self) -> Sequence[str]:
        return ("sh", "-c", self._script)


@pytest.mark.parametrize(
    "script",
    [
        "echo not-json",
        "echo '[1, 2]'",
        """echo '{"ok": "yes"}'""",
        "head -c 100000 /dev/zero | tr '\\0' x",
        """echo '{"ok": true}'; exit 3""",
    ],
    ids=["not-json", "not-an-object", "no-verdict", "a-flood", "failed-after-replying"],
)
async def test_output_that_is_not_a_reply_counts_as_no_answer(script: str) -> None:
    with pytest.raises(SandboxUnavailable, match="gave no answer"):
        await ShellGuest(script).stat("a.txt")


async def test_a_reply_of_the_wrong_shape_is_a_sandbox_fault() -> None:
    with pytest.raises(SandboxUnavailable, match="malformed reply"):
        await ShellGuest("""echo '{"ok": true, "entry": {"path": 1}}'""").stat("a.txt")
    with pytest.raises(SandboxUnavailable, match="malformed reply"):
        await ShellGuest("""echo '{"ok": true}'""").walk()
    with pytest.raises(SandboxUnavailable, match="malformed reply"):
        await ShellGuest("""echo '{"ok": true, "exit_code": "zero"}'""").exec("ls", timeout_s=5)
