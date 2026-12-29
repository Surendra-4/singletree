"""`singletree mcp list`, run as an operator runs it."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from mcp_kit import SERVER

from singletree import cli


def configured(directory: Path, *servers: str, more: str = "") -> str:
    path = directory / "singletree.toml"
    path.write_text(more + "".join(f"\n[[mcp]]\n{server}\n" for server in servers))
    return str(path)


def demo(name: str, *flags: str, options: str = "") -> str:
    command = json.dumps([sys.executable, str(SERVER), *flags])
    return f'name = "{name}"\ncommand = {command}\n{options}'


def test_the_command_says_what_each_server_offers_leaves_out_and_adds_to_the_prompt(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    listed = 'tools = ["echo", "note", "sum", "nothing"]\nmax_tools = 2'
    config = configured(tmp_path, demo("demo", options=listed))

    code = cli.main(["mcp", "list", "--config", config])

    lines = capsys.readouterr().out.splitlines()
    assert code == 0
    assert lines[0] == "demo (stdio)"
    assert lines[1].startswith("  pin: ")
    assert len(lines[1].removeprefix("  pin: ")) == 64
    assert lines[2] == "  no pin is configured"
    assert lines[3].startswith("  offered   demo_echo ('echo'), ")
    assert lines[4].startswith("  offered   demo_note ('note'), ")
    assert "  left out  'sum': over the limit of 2 tools (max_tools)" in lines
    assert "  left out  'nothing': the server has no tool of this name" in lines
    assert lines[-1].startswith("  2 offered, ")


def test_the_command_fails_for_a_server_that_is_away_and_for_a_name_that_a_web_tool_has(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = configured(
        tmp_path,
        'name = "away"\ncommand = ["/nonexistent/mcp-server"]',
        demo("web", "--extra", "fetch", options='tools = ["fetch"]'),
        more="[web]\nfetch = true\n",
    )

    code = cli.main(["mcp", "list", "--config", config])

    output = capsys.readouterr().out
    assert code == 1
    assert "away (stdio)\n  does not answer: FileNotFoundError" in output
    assert "its name is taken by a tool of Singletree itself" in output
