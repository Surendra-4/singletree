"""`singletree mcp list`, run as an operator runs it."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from mcp import types
from mcp_kit import SERVER

from singletree import cli
from singletree.config import McpServerConfig
from singletree.mcpclient import McpManager, report
from singletree.mcpclient import manager as manager_module
from singletree.protocols import SingletreeError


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
    assert lines[4] == "            Say the text back."
    assert lines[5].startswith("  offered   demo_note ('note'), ")
    assert lines[6] == "            Remember a note and count the notes."
    assert "{" not in "".join(lines)
    assert "  left out  'sum': over the limit of 2 tools (max_tools)" in lines
    assert "  left out  'nothing': the server has no tool of this name" in lines
    assert lines[-1].startswith("  2 offered, ")


def test_with_schemas_the_command_prints_the_arguments_as_the_model_is_shown_them(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = configured(tmp_path, demo("demo", options='tools = ["echo"]'))

    code = cli.main(["mcp", "list", "--schemas", "--config", config])

    lines = capsys.readouterr().out.splitlines()
    assert code == 0
    assert lines[4] == "            Say the text back."
    assert lines[5] == (
        '            {"additionalProperties":false,"properties":{"text":{"description":'
        '"What to say.","type":"string"}},"required":["text"],"type":"object"}'
    )


async def test_a_character_that_does_not_show_is_printed_as_an_escape(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hidden = "a\u202eb\U000e0041"

    async def listed(config: McpServerConfig) -> list[types.Tool]:
        schema = {"type": "object", "properties": {"unit": {"enum": [hidden, "\u00e9"]}}}
        return [types.Tool(name="t", input_schema=schema)]

    monkeypatch.setattr(report, "list_tools", listed)
    server = McpServerConfig(name="demo", command=("unused",))

    output, well = await report.report_servers([server], taken=lambda name: False, schemas=True)

    assert well
    assert "(no description)" in output
    assert '{"enum":["a\\u202eb\\udb40\\udc41","\u00e9"]}' in output


async def test_the_report_finds_a_name_taken_where_the_manager_does_and_nowhere_else(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A server that differs from its pin holds no name, and a name Singletree has is its own
    whoever else claims it."""
    lists = {"a": "b_echo", "a_b": "echo", "x": "y_t", "x_y": "t"}

    async def listed(config: McpServerConfig) -> list[types.Tool]:
        return [types.Tool(name=lists[config.name], input_schema={"type": "object"})]

    def taken(name: str) -> bool:
        return name == "x_y_t"

    monkeypatch.setattr(report, "list_tools", listed)
    monkeypatch.setattr(manager_module, "list_tools", listed)
    servers = [
        McpServerConfig(name=name, command=("unused",), pin="0" * 64 if name == "a" else None)
        for name in lists
    ]

    output, well = await report.report_servers(servers, taken=taken)
    manager = McpManager(servers, taken=taken)
    with pytest.raises(SingletreeError) as refused:
        await manager.start()
    await manager.close()

    said = [line.partition("; ")[2] for line in output.splitlines() if "; " in line]
    assert said == ["its name is taken by a tool of Singletree itself"] * 2
    assert not well
    assert str(refused.value).count(": a tool of Singletree itself and ") == 2
    assert "a_b_echo" not in str(refused.value)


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
