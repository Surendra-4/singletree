from __future__ import annotations

import re
from pathlib import Path

DEPLOY = Path(__file__).parents[1] / "deploy"


def test_the_example_env_file_explains_every_variable_of_the_compose_file() -> None:
    used = set(re.findall(r"\$\{(\w+)", (DEPLOY / "docker-compose.yml").read_text()))
    example = (DEPLOY / ".env.example").read_text()
    explained = set(re.findall(r"^#?([A-Z_]+)=", example, re.MULTILINE))

    # The project name is not in the file as a variable: docker compose reads it by itself.
    assert explained - {"COMPOSE_PROJECT_NAME"} == used
