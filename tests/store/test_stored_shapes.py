"""What is stored as JSON does not change without a migration.

A build refuses to start on a database with a migration it does not know. That is all that keeps
an older build, after a rollback, from what a newer one has written, and it goes by the
migrations alone. A session's config and the events are JSON in one column, and their models
refuse a field they do not know: an older build would start, and answer 500 for every session
that has one. So a change to a stored shape ships with a migration in both stores, and
`stored_shapes.json` holds the shapes as they were at the latest one.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import NamedTuple

import pytest
from pydantic import JsonValue, TypeAdapter

from singletree.events import EventData, SessionConfig
from singletree.store.migrations import load_migrations

RECORD = Path(__file__).with_name("stored_shapes.json")


class Shapes(NamedTuple):
    migrations: dict[str, int]  # the latest one of each store
    models: dict[str, str]  # a digest of each model that is stored, by name


def shapes_now() -> Shapes:
    # An event of every type, and through `session.created` the config, which is also a column.
    models = TypeAdapter(EventData).json_schema()["$defs"]
    return Shapes(
        {store: load_migrations(store)[-1].version for store in ("sqlite", "postgres")},
        {name: digest(schema) for name, schema in sorted(models.items())},
    )


def digest(schema: JsonValue) -> str:
    text = json.dumps(without_words(schema), sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def without_words(schema: JsonValue) -> JsonValue:
    """The schema less what no build refuses a row for: titles, descriptions and defaults."""
    if isinstance(schema, list):
        return [without_words(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    kept: dict[str, JsonValue] = {}
    for key, value in schema.items():
        if key == "properties" and isinstance(value, dict):  # its keys are the fields' names
            kept[key] = {name: without_words(field) for name, field in value.items()}
        elif key not in ("title", "description", "default"):
            kept[key] = without_words(value)
    return kept


def complaint(recorded: Shapes, now: Shapes) -> str | None:
    """What is wrong with the shapes as they are now, and what to do about it."""
    names = recorded.models.keys() | now.models.keys()
    changed = sorted(n for n in names if recorded.models.get(n) != now.models.get(n))
    behind = [s for s, latest in now.migrations.items() if latest <= recorded.migrations[s]]
    if changed and behind:
        return (
            f"{', '.join(changed)} changed. That is stored as JSON, and an older build cannot "
            f"read it: add a migration for {' and '.join(behind)} (src/singletree/store/"
            "migrations/), with only `SELECT 1;` in it if no table changes. An older build then "
            "refuses to start on such a database instead of failing on its sessions."
        )
    if recorded != now:
        record = json.dumps(now._asdict(), indent=2)
        return f"there is a new migration: put this into {RECORD.name}\n{record}"
    return None


def test_a_change_to_what_is_stored_comes_with_a_migration() -> None:
    recorded = Shapes(**json.loads(RECORD.read_text(encoding="utf-8")))
    now = shapes_now()

    assert SessionConfig.__name__ in now.models
    problem = complaint(recorded, now)
    assert problem is None, problem


AT_5_AND_7 = Shapes({"sqlite": 5, "postgres": 7}, {"Budgets": "a", "Usage": "b"})


@pytest.mark.parametrize(
    ("migrations", "models", "says"),
    [
        ((5, 7), {"Budgets": "a", "Usage": "b"}, None),
        ((5, 7), {"Budgets": "x", "Usage": "b"}, "Budgets changed.*for sqlite and postgres"),
        ((5, 7), {"Budgets": "a"}, "Usage changed"),
        ((5, 7), {"Budgets": "a", "Usage": "b", "Check": "c"}, "Check changed"),
        ((6, 7), {"Budgets": "x", "Usage": "b"}, "Budgets changed.*for postgres "),
        ((6, 8), {"Budgets": "x", "Usage": "b"}, "put this into stored_shapes.json"),
        ((6, 7), {"Budgets": "a", "Usage": "b"}, "put this into stored_shapes.json"),
    ],
)
def test_the_record_moves_only_with_the_migrations(
    migrations: tuple[int, int], models: dict[str, str], says: str | None
) -> None:
    now = Shapes(dict(zip(("sqlite", "postgres"), migrations, strict=True)), models)

    problem = complaint(AT_5_AND_7, now)

    if says is None:
        assert problem is None
    else:
        assert problem is not None
        assert re.search(says, problem)


def test_only_what_a_build_can_refuse_changes_a_digest() -> None:
    def model(**fields: JsonValue) -> str:
        return digest({"type": "object", "properties": fields})

    text: JsonValue = {"type": "string"}
    steps: JsonValue = {"type": "integer", "title": "Steps", "description": "a", "default": 40}
    reworded: JsonValue = {"type": "integer", "title": "Count", "description": "b", "default": 50}
    retyped: JsonValue = {"type": "number", "title": "Steps", "description": "a", "default": 40}

    # A field may itself be called `title`.
    before = model(steps=steps, title=text)

    assert model(steps=reworded, title=text) == before
    assert model(steps=retyped, title=text) != before
    assert model(steps=steps) != before
