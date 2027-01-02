"""Which files a request names, and how the workspace is searched for them."""

from __future__ import annotations

import pytest

from singletree.events import FilesProbed
from singletree.filenames import MAX_NAMES, named_files, probe
from singletree.protocols import DirEntry, SandboxError


@pytest.mark.parametrize(
    ("text", "names"),
    [
        ("Write the answer to `answer.txt`.", ("answer.txt",)),
        ("Fix `src/app.py` and update `README.md`.", ("src/app.py", "README.md")),
        ("Pack it into `dist/site.tar.gz`.", ("dist/site.tar.gz",)),
        ("Settings go in `config/.env`.", ("config/.env",)),
        ("Read `./notes.txt` and `notes.txt` again.", ("notes.txt",)),
        ("Put it in `a//b/./c.json`.", ("a/b/c.json",)),
        ("The file is `Data.CSV`.", ("Data.CSV",)),
        # No extension: a verb that makes a file comes right before it.
        ("Write `SHA256SUMS` with a line per file.", ("SHA256SUMS",)),
        ("Create a file named `Makefile`.", ("Makefile",)),
        ("Then make the new file called `VERSION`.", ("VERSION",)),
        ("Generate   `out/REPORT`", ("out/REPORT",)),
        ("create a `.env` file", (".env",)),
    ],
)
def test_a_backticked_path_with_a_file_extension_or_after_a_making_verb_is_a_name(
    text: str, names: tuple[str, ...]
) -> None:
    assert named_files(text) == names


@pytest.mark.parametrize(
    "text",
    [
        "Use `cache.get` instead of `item.qty`.",  # members of code
        "Call `os.path.join` and `json.loads`.",
        "It broke in `v1.2` and `3.14`.",  # versions
        "Remove the `console.log` calls and read `process.env` and `Math.log`.",
        "Run it with `--force` or `-o out.txt`.",  # flags
        "Look for `ERROR` and `TODO` in the log.",  # words
        "Every `*.py` file and `src/**/x.txt`",  # globs
        "Check `/etc/hosts` and `/workspace/a.txt`.",  # absolute paths
        "Go to `../secret.txt` or `a/../../b.txt`.",  # out of the workspace
        "Nothing under `.singletree/outputs/c1.txt`.",  # the harness's own directory
        "Save the result to `result`.",  # only follows "to"
        "Write it to `out`.",
        "Rewrite `NOTES` and overwrite `LOG`.",  # a verb inside a longer word
        "Convert every `.md` file to `.html`.",  # extensions, not files
        "Put files in `build/`.",  # a directory
        "The name is `my file.txt`.",  # whitespace
        "Use `a.txt;rm` or `$HOME/x.txt`.",  # characters no name is spelt with
        "```\nwrite `inside.txt` here\n```",  # a code block
        "Say `` and `   `.",
    ],
)
def test_code_flags_words_globs_and_paths_out_of_the_workspace_are_not_names(text: str) -> None:
    assert named_files(text) == ()


def test_the_names_of_a_later_message_follow_those_of_earlier_ones_each_once() -> None:
    first = named_files("Write `a.txt` and `b.txt`.")
    assert named_files("Now `b.txt`, `c.txt` and `a.txt`.", first) == ("a.txt", "b.txt", "c.txt")


def test_at_most_five_names_are_kept_the_first_ones_written() -> None:
    text = " ".join(f"`f{number}.txt`" for number in range(8))
    assert named_files(text) == tuple(f"f{number}.txt" for number in range(MAX_NAMES))
    assert named_files("`late.txt`", named_files(text)) == named_files(text)


def test_a_name_after_a_code_block_is_still_a_name() -> None:
    text = "Given\n```sh\necho `cat in.txt`\n```\nwrite `SUMS`."
    assert named_files(text) == ("SUMS",)


class Workspace:
    """A sandbox that holds these files, and refuses to look at `locked.txt` or, when asked
    to, to list itself."""

    def __init__(self, *files: str, listing_fails: bool = False) -> None:
        self.files = files
        self.listing_fails = listing_fails
        self.walks = 0

    async def stat(self, path: str) -> DirEntry | None:
        if path == "locked.txt":
            raise SandboxError("locked.txt cannot be inspected")
        if path in self.files:
            return DirEntry(path=path, is_dir=False)
        if any(file.startswith(path + "/") for file in self.files):
            return DirEntry(path=path, is_dir=True)
        return None

    async def walk(self, path: str = ".", *, max_entries: int = 2000) -> list[DirEntry]:
        self.walks += 1
        if self.listing_fails:
            raise SandboxError("the listing failed")
        return [DirEntry(path=file, is_dir=False) for file in self.files]


async def test_the_probe_reports_what_is_missing_and_up_to_two_files_of_its_name() -> None:
    workspace = Workspace(
        "done.txt",
        "release/SHA256SUMS",
        "old/SHA256SUMS",
        "more/SHA256SUMS",
        ".singletree/outputs/answer.txt",
        "src/lib/answer.txt",
    )
    probed = await probe(workspace, ["done.txt", "SHA256SUMS", "answer.txt", "gone.txt"])
    assert probed == FilesProbed(
        names=("done.txt", "SHA256SUMS", "answer.txt", "gone.txt"),
        missing=("SHA256SUMS", "answer.txt", "gone.txt"),
        found={
            "SHA256SUMS": ("release/SHA256SUMS", "old/SHA256SUMS"),
            "answer.txt": ("src/lib/answer.txt",),
        },
    )


async def test_a_directory_or_a_path_the_sandbox_will_not_look_at_is_not_missing() -> None:
    workspace = Workspace("out/a.txt")
    probed = await probe(workspace, ["out", "locked.txt"])
    assert probed == FilesProbed(names=("out", "locked.txt"))
    assert workspace.walks == 0  # nothing is missing, so nothing is searched for


async def test_a_listing_that_fails_leaves_the_missing_file_without_places() -> None:
    workspace = Workspace("x/a.txt", listing_fails=True)
    probed = await probe(workspace, ["a.txt"])
    assert probed == FilesProbed(names=("a.txt",), missing=("a.txt",))
