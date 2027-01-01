"""Pi (`@earendil-works/pi-coding-agent`) in JSON mode: one prompt, events on stdout, then exit.

The model is a custom provider in `~/.pi/agent/models.json` with the "openai-completions" API,
as Pi's documentation configures an OpenAI-compatible server. Pi's own llama.cpp support wants
llama.cpp's router mode, which the arena's single-model server is not.
"""

from __future__ import annotations

import json
from pathlib import Path

from ..core import Adapter, Attempt, Launch

VERSION = "1.12.0"
PACKAGE = "/opt/pi/npm/lib/node_modules/@earendil-works/pi-coding-agent"
PROVIDER = "arena"
# Pi compacts when the free context falls below `reserveTokens`, 16384 by default, which in a
# 16384-token window is before every turn. So it is lowered for the window, and the recent
# turns kept whole are half of it (the default, 20000, is more than the window).
COMPACTION = {"reserveTokens": 4096, "keepRecentTokens": 8192}


def launch(attempt: Attempt) -> Launch:
    agent = attempt.home / ".pi" / "agent"
    agent.mkdir(parents=True)
    model = {"id": attempt.model, "contextWindow": attempt.context_window}
    provider = {
        "baseUrl": attempt.base_url,
        "api": "openai-completions",
        "apiKey": "arena",
        "models": [model],
    }
    settings = {"compaction": COMPACTION}
    (agent / "models.json").write_text(json.dumps({"providers": {PROVIDER: provider}}, indent=2))
    (agent / "settings.json").write_text(json.dumps(settings, indent=2))
    argv = [
        "/opt/pi/node/bin/node",
        f"{PACKAGE}/dist/bundle/cli.js",
        "--mode",
        "json",
        "--no-session",
        "--provider",
        PROVIDER,
        "--model",
        attempt.model,
        "--",
        attempt.prompt,
    ]
    return Launch(
        argv=argv,
        env={"PI_OFFLINE": "1"},  # no version check or model catalogue from pi.dev
        settings={"models.json": provider, "settings.json": settings, "turn_cap": None},
    )


ADAPTER = Adapter(
    name="pi",
    version=VERSION,
    dockerfile=Path(__file__).with_name("pi.Dockerfile"),
    launch=launch,
    build_args={"PI_VERSION": VERSION},
)
