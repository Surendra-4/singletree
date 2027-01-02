"""Mingbird's one-shot command, `ollama_agent.py MODEL TASKFILE WORKDIR`, unattended.

Its backend is an OpenAI-compatible server (`local_backend` in ~/.ollama_agent/config.json), so
it calls no Ollama API. The prompt is its task file, kept outside the workspace. `AGENT_CTX`
tells it the window (it assumes 131072), and it reads no time budget out of the task's text, as
its code asks of comparison runs: the arena's clock ends the run. Its 200-turn cap is fixed in
its code. The rest is its default: no temperature or thinking field sent, at most 8192 tokens
per answer, its small-model mode for a 4B model.

It writes its state into the workspace (`.agent_state.json`, `todo.json`, `.mingbird/`,
`.mingbird_trash/`); those are left out of the graded copy. It also leaves `<file>.bak` next to
each file it edits, and before a shell command that rewrites a named file, as a backup the model
is told about. Those are left out too (`own_suffixes`), except a `.bak` the task itself has: if
Mingbird writes its backup over one of those, the grader sees the change.

On LRAB, its authors' benchmark, it is started as their runner starts it: on the task file their
runner puts in the workspace, without `--new` (so that a command started again goes on from its
checkpoint), and with the command output it had when their tables were made
(`AGENT_SLIM_OUTPUT=0`).
"""

from __future__ import annotations

import json
from pathlib import Path

from ..core import HOME, WORK, Adapter, Attempt, Launch
from ..lrab import PROMPT_FILE, SETS

VERSION = "3.4.2"
COMMIT = "890897e89f3c4f04211f9ba498f56d765f8e67cf"  # the tag's
TASK = "task.md"  # under HOME


def launch(attempt: Attempt) -> Launch:
    config = {"local_backend": {"type": "openai", "base_url": attempt.base_url, "api_key": "arena"}}
    (attempt.home / ".ollama_agent").mkdir()
    (attempt.home / ".ollama_agent" / "config.json").write_text(json.dumps(config, indent=2))
    env = {
        "AGENT_UNATTENDED": "1",  # refuses anything that would ask for a confirmation
        "AGENT_CTX": str(attempt.context_window),
        "AGENT_TIME_BUDGET_PARSE": "0",
    }
    if attempt.task.suite in SETS:
        env["AGENT_SLIM_OUTPUT"] = "0"
        task, new = f"{WORK}/{PROMPT_FILE}", []
    else:
        (attempt.home / TASK).write_text(attempt.prompt, encoding="utf-8")
        task, new = f"{HOME}/{TASK}", ["--new"]
    argv = [
        "/usr/bin/python3",
        "/opt/mingbird/app/ollama_agent.py",
        attempt.model,
        task,
        WORK,
        *new,
    ]
    return Launch(argv=argv, env=env, settings={"config.json": config, "env": env, "turn_cap": 200})


ADAPTER = Adapter(
    name="mingbird",
    version=VERSION,
    dockerfile=Path(__file__).with_name("mingbird.Dockerfile"),
    launch=launch,
    build_args={"MINGBIRD_VERSION": VERSION, "MINGBIRD_COMMIT": COMMIT},
    own_dirs=(
        ".agent_state.json",
        ".agent_state.meta.json",
        ".mingbird",
        ".mingbird_trash",
        "todo.json",
    ),
    own_suffixes=(".bak",),
)
