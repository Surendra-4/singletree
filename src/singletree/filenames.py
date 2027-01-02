"""The files a user's request names, and whether the workspace holds them.

A small model often gives as text what the request asked it to write to a file, or writes the
file into another folder. Before a final answer is accepted the engine looks for the files the
request named (see `decide._missing_files`).

A name is a backticked token spelt as a path inside the workspace that ends in a common file
extension, or that follows a verb that makes a file: "write `SHA256SUMS`". The extensions are
a short list on purpose: code in backticks (`cache.get`, `os.path`, `v1.2`) must not be taken
for a file, because the model would be asked to create it.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from singletree.events import FilesProbed
from singletree.protocols import HARNESS_DIR, Sandbox, SandboxError

MAX_NAMES = 5  # looked for in one run, the first ones written
_SAME_NAMED = 2  # files of a missing file's name found elsewhere, at most

_EXTENSIONS = frozenset(
    (  # noqa: SIM905 - words read better than a column of sixty quoted ones
        "txt md rst json jsonl ndjson csv tsv py pyi ipynb js mjs cjs ts tsx jsx html htm css "
        "scss xml svg yaml yml toml ini cfg conf env log sh bash sql rs go java kt c h cc cpp hpp "
        "cs rb php swift lua lock tar gz tgz zip bz2 xz pdf png jpg jpeg gif diff patch"
    ).split()
)
# Objects whose members in backticks look like file names: `console.log`, `process.env`.
_CODE_OBJECTS = frozenset({"console", "process", "math", "np", "self", "this"})
_FENCE = re.compile(r"```.*?(?:```|\Z)", re.DOTALL)  # a code block: not the request's words
_SPAN = re.compile(r"`([^`\n]+)`")
_PATH = re.compile(r"[A-Za-z0-9._/-]+")
_MAKES = re.compile(
    r"\b(?:write|create|save|generate|produce|make)(?:\s+(?:a|the))?(?:\s+new)?(?:\s+file)?"
    r"(?:\s+(?:named|called))?\s+$",
    re.IGNORECASE,
)


def named_files(text: str, before: Sequence[str] = ()) -> tuple[str, ...]:
    """`before`, the names of earlier messages, then the files `text` names that it does not
    hold, in the order written: at most MAX_NAMES in all, each relative to the workspace."""
    names = dict.fromkeys(before)
    text = _FENCE.sub("\n", text)
    for span in _SPAN.finditer(text):
        path = _workspace_path(span[1])
        if path is not None and (_has_extension(path) or _MAKES.search(text, 0, span.start())):
            names.setdefault(path)
    return tuple(names)[:MAX_NAMES]


def _workspace_path(token: str) -> str | None:
    """The token as a path relative to the workspace root, or None when it is not one: a flag,
    an absolute path, a directory, one that climbs out or into the harness's own directory."""
    if not _PATH.fullmatch(token) or token.startswith(("-", "/")) or token.endswith("/"):
        return None
    parts = [part for part in token.split("/") if part not in ("", ".")]
    if not parts or ".." in parts or parts[0] == HARNESS_DIR:
        return None
    return "/".join(parts)


def _has_extension(path: str) -> bool:
    base = path.rpartition("/")[2]
    stem, dot, extension = base.rpartition(".")
    if not dot or extension.lower() not in _EXTENSIONS:
        return False
    if path == base:
        # Alone, `.md` is how a request names an extension ("every `.md` file"), and
        # `console.log` is code.
        return bool(stem) and stem.lower() not in _CODE_OBJECTS
    return True


async def probe(sandbox: Sandbox, names: Sequence[str]) -> FilesProbed:
    """Which of these paths hold nothing, and where else files of their names are. A path the
    sandbox will not look at counts as there: the model is only told of a file known to be
    missing. Raises SandboxUnavailable."""
    missing = [name for name in names if not await _there(sandbox, name)]
    found: dict[str, tuple[str, ...]] = {}
    if missing:
        try:
            entries = await sandbox.walk(".")
        except SandboxError:
            entries = []
        for name in missing:
            base = name.rpartition("/")[2]
            same = [
                entry.path
                for entry in entries
                if not entry.is_dir
                and entry.path.rpartition("/")[2] == base
                and entry.path.split("/")[0] != HARNESS_DIR
            ]
            if same:
                found[name] = tuple(same[:_SAME_NAMED])
    return FilesProbed(names=tuple(names), missing=tuple(missing), found=found)


async def _there(sandbox: Sandbox, path: str) -> bool:
    try:
        return await sandbox.stat(path) is not None
    except SandboxError:
        return True
