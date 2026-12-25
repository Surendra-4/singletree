"""`open_models` builds one client per endpoint and hands them out by name."""

from __future__ import annotations

import pytest

from singletree.config import EndpointConfig
from singletree.model import OpenAICompatClient, ScriptedClient, open_models
from singletree.protocols import NotFound


async def test_open_models_picks_the_client_by_backend() -> None:
    scripted = EndpointConfig(name="demo", base_url="", model="scripted", backend="scripted")
    local = EndpointConfig(name="local", base_url="http://127.0.0.1:9/v1", model="tiny")
    models = open_models([scripted, local])

    assert models.names() == ["demo", "local"]
    assert models.get("demo")[0] is scripted
    assert isinstance(models.get("demo")[1], ScriptedClient)
    assert isinstance(models.get("local")[1], OpenAICompatClient)
    with pytest.raises(NotFound):
        models.get("missing")
    await models.close()
