"""mini-swe-agent's `mini` command, unattended: `--yolo` runs each command without asking and
`--exit-immediately` ends the run when the agent submits. Its default configuration, `mini.yaml`,
is used as it is, with the model endpoint and the context window added."""

from __future__ import annotations

import json
from pathlib import Path

from ..core import HOME, Adapter, Attempt, Launch

VERSION = "3.1.0"
VENV = "/opt/mini-swe-agent/venv"


def launch(attempt: Attempt) -> Launch:
    overrides = [
        f"model.model_kwargs.api_base={attempt.base_url}",
        f"model.context_window={attempt.context_window}",  # it refuses to guess one
    ]
    argv = [
        f"{VENV}/bin/mini",
        "--yolo",
        "--exit-immediately",
        "--cost-limit",
        "0",  # no limit: a local model has no price
        "--model",
        f"openai/{attempt.model}",
        "--config",
        "mini.yaml",
        *(part for override in overrides for part in ("--config", override)),
        "--output",
        f"{HOME}/trajectory.json",
        "--task",
        attempt.prompt,
    ]
    env = {
        "MSWEA_CONFIGURED": "true",  # no first-run questions
        "MSWEA_COST_TRACKING": "ignore_errors",
        "OPENAI_API_KEY": "arena",
        "LITELLM_LOCAL_MODEL_COST_MAP": "True",  # no download of prices at start
    }
    return Launch(
        argv=argv,
        env=env,
        settings={"config": ["mini.yaml", *overrides], "cost_limit": 0, "step_limit": 0},
    )


def extras(home: Path) -> dict[str, object]:
    """How mini-swe-agent says its run ended, from its trajectory file."""
    trajectory = home / "trajectory.json"
    if not trajectory.is_file():
        return {"trajectory": None}
    info = json.loads(trajectory.read_text("utf-8")).get("info", {})
    return {
        "exit_status": info.get("exit_status"),
        "api_calls": info.get("model_stats", {}).get("api_calls"),
        "mini_version": info.get("mini_version"),
    }


ADAPTER = Adapter(
    name="mini-swe-agent",
    version=VERSION,
    dockerfile=Path(__file__).with_name("mini-swe-agent.Dockerfile"),
    launch=launch,
    build_args={"MINI_VERSION": VERSION},
    extras=extras,
)
