"""OpenCode (`opencode run`), headless: one prompt, its events as JSON lines on stdout, then exit.

The model is a custom provider in the global configuration, ~/.config/opencode/opencode.json,
on OpenCode's bundled OpenAI-compatible package (nothing is downloaded), with the window as the
model's context limit. `--auto` approves what its default policy would ask about (reading
`.env` files; everything else it allows without asking), where a headless run would refuse it.
`--title` names the session, so OpenCode does not ask the model for a title: a call on the
server's one slot that does nothing for the task. It has no step cap unless one is set.

Compaction keeps 15000 recent tokens by default, more than a 16384-token window holds once it
is compacting, so the kept part is set to half the window, as for Pi.
"""

from __future__ import annotations

import json
from pathlib import Path

from ..core import Adapter, Attempt, Launch

VERSION = "2.7.0"
OPENCODE = "/opt/opencode/bin/opencode"
PROVIDER = "arena"


def launch(attempt: Attempt) -> Launch:
    model = {"limit": {"context": attempt.context_window}}
    provider = {
        "package": "@opencode/ai/providers/openai-compatible",
        "settings": {"baseURL": attempt.base_url, "apiKey": "arena"},
        "models": {attempt.model: model},
    }
    config = {
        "providers": {PROVIDER: provider},
        "compaction": {"keep": {"tokens": attempt.context_window // 2}},
    }
    home = attempt.home / ".config" / "opencode"
    home.mkdir(parents=True)
    (home / "opencode.json").write_text(json.dumps(config, indent=2))
    env = {
        "OPENCODE_DISABLE_AUTOUPDATE": "1",
        "OPENCODE_DISABLE_MODELS_FETCH": "1",  # its built-in model catalogue is used instead
    }
    argv = [
        OPENCODE,
        "run",
        "--standalone",
        "--auto",
        "--format",
        "json",
        "--title",
        "arena",
        "--model",
        f"{PROVIDER}/{attempt.model}",
        attempt.prompt,
    ]
    return Launch(
        argv=argv, env=env, settings={"opencode.json": config, "env": env, "turn_cap": None}
    )


ADAPTER = Adapter(
    name="opencode",
    version=VERSION,
    dockerfile=Path(__file__).with_name("opencode.Dockerfile"),
    launch=launch,
)
