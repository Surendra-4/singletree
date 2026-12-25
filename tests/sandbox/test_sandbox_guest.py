"""The path rules every driver shares."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from singletree.sandbox import guest
from singletree.sandbox.guest import Refused, normalize, resolve


@pytest.mark.parametrize(
    ("given_path", "expected"),
    [
        ("src/app.py", "src/app.py"),
        ("./src//app.py", "src/app.py"),
        ("src/", "src"),
        ("", "."),
        (".", "."),
        ("/workspace", "."),
        ("/workspace/", "."),
        ("/workspace/src/app.py", "src/app.py"),
        ("src/../README.md", "README.md"),
        ("a/b/../../c", "c"),
        ("a\\b", "a\\b"),
    ],
)
def test_normalize_gives_each_file_one_spelling(given_path: str, expected: str) -> None:
    assert normalize(given_path) == expected


@pytest.mark.parametrize(
    "path",
    [
        "..",
        "../secret",
        "src/../../secret",
        "/",
        "/etc/passwd",
        "/workspace/../etc/passwd",
        "/workspaces/x",
        "src/\0app.py",
    ],
)
def test_normalize_refuses_paths_that_leave_the_workspace(path: str) -> None:
    with pytest.raises(Refused):
        normalize(path)


_parts = st.sampled_from(["a", "b.py", "..", ".", "", "workspace", "c d", "\0", "é"])


@given(st.booleans(), st.lists(_parts, max_size=8))
def test_normalize_never_returns_a_path_that_escapes(absolute: bool, parts: list[str]) -> None:
    path = ("/" if absolute else "") + "/".join(parts)
    try:
        relative = normalize(path)
    except Refused:
        return
    assert not relative.startswith("/")
    assert "\0" not in relative
    assert ".." not in relative.split("/")
    assert os.path.normpath(relative) == relative
    assert normalize(relative) == relative


def test_resolve_follows_links_that_stay_inside(tmp_path: Path) -> None:
    (tmp_path / "real").mkdir()
    (tmp_path / "real" / "f.txt").write_text("x")
    (tmp_path / "alias").symlink_to("real")

    assert resolve(str(tmp_path), "alias/f.txt") == ("alias/f.txt", str(tmp_path / "real/f.txt"))


def test_resolve_refuses_links_that_leave(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    (tmp_path / "outside").mkdir()
    (root / "file_link").symlink_to("/etc/passwd")
    (root / "dir_link").symlink_to(tmp_path / "outside")
    (root / "dangling").symlink_to(tmp_path / "not-there")
    (root / "climb").symlink_to("..")

    for path in ("file_link", "dir_link/x", "dangling", "climb/outside", "climb"):
        with pytest.raises(Refused, match="symbolic link"):
            resolve(str(root), path)


def test_resolve_works_when_the_root_itself_is_behind_a_link(tmp_path: Path) -> None:
    (tmp_path / "real-root").mkdir()
    (tmp_path / "root").symlink_to("real-root")

    assert resolve(str(tmp_path / "root"), "f") == ("f", str(tmp_path / "real-root" / "f"))


def test_a_listing_ends_when_its_paths_add_up_to_too_much_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for index in range(10):
        (tmp_path / f"{index}-{'x' * 98}").write_text("")
    monkeypatch.setattr(guest, "_LISTING_CHARS", 250)

    listed, unreadable = guest.walk(str(tmp_path), ".", max_entries=1000)

    assert [entry["path"][0] for entry in listed] == ["0", "1", "2"]
    assert unreadable == 0
