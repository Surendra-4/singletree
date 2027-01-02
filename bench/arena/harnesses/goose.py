"""Goose (`goose run`), headless: one prompt given with `-t`, no session kept, its events as JSON
lines on stdout, then exit.

Its `openai` provider is pointed at the proxy by environment variables, as Goose's documentation
configures an OpenAI-compatible server, and `GOOSE_CONTEXT_LIMIT` tells it the window (for a
model it does not know it would assume 128k). Only the developer extension is loaded (write,
edit, shell, tree, read_image), as Goose's own benchmark runs load a named set of extensions
rather than a user's profile. Its turn cap stays at the default, 1000, which no attempt within
the arena's budgets can reach.
"""

from __future__ import annotations

from pathlib import Path

from ..core import Adapter, Attempt, Launch

VERSION = "1.64.0"
GOOSE = "/opt/goose/bin/goose"


def launch(attempt: Attempt) -> Launch:
    env = {
        "GOOSE_PROVIDER": "openai",
        "GOOSE_MODEL": attempt.model,
        "OPENAI_HOST": attempt.base_url.removesuffix("/v1"),
        "OPENAI_BASE_PATH": "v1/chat/completions",
        "OPENAI_API_KEY": "arena",
        "GOOSE_CONTEXT_LIMIT": str(attempt.context_window),
        "GOOSE_MODE": "auto",  # runs every tool without asking; headless, the others stop the run
        "GOOSE_DISABLE_KEYRING": "1",
        "GOOSE_TELEMETRY_OFF": "1",
        # After the first message Goose asks the model for a session title: a call on the
        # server's one slot that does nothing for the task, and no session is kept to show it.
        "GOOSE_DISABLE_SESSION_NAMING": "true",
    }
    argv = [
        GOOSE,
        "run",
        "--no-profile",
        "--with-builtin",
        "developer",
        "--no-session",
        "--output-format",
        "stream-json",
        "-t",
        attempt.prompt,
    ]
    return Launch(
        argv=argv, env=env, settings={"env": env, "extensions": ["developer"], "turn_cap": 1000}
    )


ADAPTER = Adapter(
    name="goose",
    version=VERSION,
    dockerfile=Path(__file__).with_name("goose.Dockerfile"),
    launch=launch,
)
