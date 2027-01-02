"""little-coder: Pi with its extensions for small local models, in Pi's JSON mode: one prompt,
events on stdout, then exit.

The model is an entry for its `llamacpp` provider (an OpenAI-compatible one; it does not need
llama.cpp's router mode) in the models file `LITTLE_CODER_MODELS_FILE` names, with the window.
Everything else is little-coder's own default: its system prompt and tools, the compaction it
sets for the window, its per-turn thinking budget, the temperature of its default profile.
`accept-all` runs every tool without asking; little-coder has no turn cap unless one is set.
"""

from __future__ import annotations

import json
from pathlib import Path

from ..core import HOME, Adapter, Attempt, Launch

VERSION = "1.21.0"
ROOT = "/opt/little-coder"
MODELS = ".config/little-coder/models.json"  # under HOME


def launch(attempt: Attempt) -> Launch:
    model = {"id": attempt.model, "contextWindow": attempt.context_window}
    provider = {
        "api": "openai-completions",
        "baseUrl": attempt.base_url,
        "apiKey": "arena",
        "models": [model],
    }
    models = {"default": f"llamacpp/{attempt.model}", "providers": {"llamacpp": provider}}
    (attempt.home / MODELS).parent.mkdir(parents=True)
    (attempt.home / MODELS).write_text(json.dumps(models, indent=2))
    env = {
        "LITTLE_CODER_MODELS_FILE": f"{HOME}/{MODELS}",
        "LLAMACPP_BASE_URL": attempt.base_url,
        "LLAMACPP_API_KEY": "arena",
        "LITTLE_CODER_PERMISSION_MODE": "accept-all",
        "LITTLE_CODER_NO_UPDATE_CHECK": "1",
        "PI_OFFLINE": "1",  # no version check or model catalogue from pi.dev
    }
    argv = [
        f"{ROOT}/node/bin/node",
        f"{ROOT}/npm/lib/node_modules/little-coder/bin/little-coder.mjs",
        "--no-update-check",
        "--mode",
        "json",
        "--no-session",
        "--model",
        f"llamacpp/{attempt.model}",
        "--",
        attempt.prompt,
    ]
    return Launch(
        argv=argv, env=env, settings={"models.json": models, "env": env, "turn_cap": None}
    )


ADAPTER = Adapter(
    name="little-coder",
    version=VERSION,
    dockerfile=Path(__file__).with_name("little-coder.Dockerfile"),
    launch=launch,
    build_args={"LITTLE_CODER_VERSION": VERSION},
)
