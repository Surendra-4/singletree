"""What the API says of the web tools, and which sessions may ask for them."""

from __future__ import annotations

import pytest

from singletree.config import WebConfig

from .harness import api_config, launch

ASKING = {"config": {"features": {"web": True}}}
SEARCH_URL = "http://127.0.0.1:8888"


@pytest.mark.parametrize(
    ("web", "offer"),
    [
        (WebConfig(fetch=True), {"fetch": True, "search": False}),
        (WebConfig(search_url=SEARCH_URL), {"fetch": False, "search": True}),
    ],
)
async def test_a_server_with_web_tools_says_so_and_takes_a_session_that_asks(
    web: WebConfig, offer: dict[str, bool]
) -> None:
    async with launch(config=api_config(web=web)) as harness:
        meta = (await harness.client.get("/v1/meta")).json()
        response = await harness.client.post("/v1/sessions", json=ASKING)
        unasked = await harness.client.post("/v1/sessions", json={})

    assert meta["web"] == offer
    assert meta["default_config"]["features"]["web"] is False
    assert response.status_code == 201
    assert response.json()["config"]["features"]["web"] is True
    assert unasked.json()["config"]["features"]["web"] is False


async def test_a_session_that_asks_a_server_without_web_tools_is_refused() -> None:
    async with launch() as harness:
        response = await harness.client.post("/v1/sessions", json=ASKING)

    assert response.status_code == 422
    assert response.json()["error"] == {
        "kind": "invalid_request",
        "message": (
            "config.features.web: this server has no web tools; its operator turns them on "
            "with web.fetch or web.search_url"
        ),
    }
