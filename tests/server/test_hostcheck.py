"""Which Host and Origin headers the server answers: a server without keys must not be driven
by a page of another site, whether through DNS rebinding or a plain cross-site request."""

from __future__ import annotations

from pathlib import Path

import pytest

from singletree.config import ServerConfig
from singletree.events import MessageDelivered, RunStarted, SessionConfig, UserMessage
from singletree.server.hostcheck import allowed_hosts
from singletree.settings import load_config

from .harness import Harness, api_config, client_for, launch, local_client

LOOPBACK = {"localhost", "127.0.0.1", "::1"}
COMPOSE = Path(__file__).parents[2] / "deploy" / "docker-compose.yml"
DOCKERFILE = Path(__file__).parents[2] / "deploy" / "Dockerfile"


def keyless(**changes: object) -> ServerConfig:
    return api_config(auth="none", **changes)


# ---- which hosts are allowed


def test_a_server_with_keys_answers_to_any_host_unless_told_otherwise() -> None:
    assert allowed_hosts(ServerConfig()) == frozenset()
    assert allowed_hosts(ServerConfig(host="0.0.0.0")) == frozenset()
    assert allowed_hosts(ServerConfig(allowed_hosts=("api.example",))) == {"api.example"}


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("127.0.0.1", LOOPBACK),
        ("0.0.0.0", LOOPBACK),
        ("::", LOOPBACK),
        ("192.168.1.20", LOOPBACK | {"192.168.1.20"}),
        ("Box.Local", LOOPBACK | {"box.local"}),
        ("fe80::1", LOOPBACK | {"fe80::1"}),
    ],
)
def test_a_server_without_keys_answers_to_this_machine_and_its_one_address(
    host: str, expected: set[str]
) -> None:
    assert allowed_hosts(ServerConfig(auth="none", host=host)) == expected


def test_configured_hosts_replace_the_default_and_an_empty_list_allows_any() -> None:
    named = ServerConfig(auth="none", allowed_hosts=("Singletree.Example", "[2001:db8::7]"))

    assert allowed_hosts(named) == {"singletree.example", "2001:db8::7"}
    assert allowed_hosts(ServerConfig(auth="none", allowed_hosts=())) == frozenset()


# ---- the Host header


@pytest.mark.parametrize("host", ["attacker.example", "attacker.example:8642", "10.0.0.5", ""])
@pytest.mark.parametrize(
    ("method", "path"),
    [("GET", "/v1/sessions"), ("POST", "/v1/sessions"), ("GET", "/"), ("GET", "/metrics")],
)
async def test_a_keyless_server_refuses_a_host_that_is_not_its_own(
    host: str, method: str, path: str
) -> None:
    """What a rebinding page sends: the stranger's name, resolved to this server's address."""
    async with launch(config=keyless()) as harness:
        response = await local_client(harness.app).request(method, path, headers={"Host": host})
        sessions = await local_client(harness.app).get("/v1/sessions")

    assert response.status_code == 421
    error = response.json()["error"]
    assert error["kind"] == "host_not_allowed"
    assert "allowed_hosts" in error["message"]
    assert response.headers["x-content-type-options"] == "nosniff"
    assert sessions.json()["sessions"] == []


@pytest.mark.parametrize(
    "host",
    [
        "localhost",
        "localhost:8642",
        "LocalHost:8642",
        "localhost.:8642",
        "127.0.0.1",
        "127.0.0.1:9000",
        "[::1]",
        "[::1]:8642",
    ],
)
async def test_a_keyless_server_answers_to_its_own_names_with_or_without_a_port(
    host: str,
) -> None:
    async with launch(config=keyless()) as harness:
        response = await local_client(harness.app).get("/v1/sessions", headers={"Host": host})

    assert response.status_code == 200


@pytest.mark.parametrize("path", ["/healthz", "/readyz"])
async def test_probes_are_answered_whatever_the_host_and_origin(path: str) -> None:
    async with launch(config=keyless()) as harness:
        response = await local_client(harness.app).get(
            path, headers={"Host": "10.42.0.7:8642", "Origin": "https://elsewhere.example"}
        )

    assert response.status_code == 200


async def test_configured_hosts_are_the_only_ones_answered_even_with_a_key() -> None:
    config = api_config(allowed_hosts=("singletree.example",))
    async with launch(config=config) as harness:
        named = await harness.client.get("/v1/sessions", headers={"Host": "singletree.example:443"})
        other = await harness.client.get("/v1/sessions", headers={"Host": "127.0.0.1:8642"})
        probe = await harness.client.get("/healthz", headers={"Host": "127.0.0.1:8642"})

    assert named.status_code == 200
    assert other.status_code == 421
    assert probe.status_code == 200


# ---- the Origin header


@pytest.mark.parametrize(
    ("host", "origin"),
    [
        ("127.0.0.1:8642", "http://127.0.0.1:8642"),
        ("localhost:8642", "http://LOCALHOST:8642"),
        ("[::1]:8642", "http://[::1]:8642"),
        ("localhost", "https://localhost"),  # behind a proxy that ends TLS: no port either side
    ],
)
async def test_a_keyless_server_takes_requests_from_its_own_pages(host: str, origin: str) -> None:
    async with launch(config=keyless()) as harness:
        client = local_client(harness.app)
        headers = {"Host": host, "Origin": origin}

        created = await client.post("/v1/sessions", headers=headers)
        listed = await client.get("/v1/sessions", headers=headers)

    assert created.status_code == 201
    assert listed.status_code == 200


@pytest.mark.parametrize(
    "origin",
    [
        "https://evil.example",
        "http://127.0.0.1:3000",  # another server on this machine
        "http://localhost:8642",  # the same server under another of its names
        "http://127.0.0.1",
        "null",
    ],
)
async def test_a_keyless_server_refuses_what_a_page_of_another_origin_sends(origin: str) -> None:
    working = [
        UserMessage(message_id="m1", text="go"),
        RunStarted(run_id="r1"),
        MessageDelivered(message_id="m1"),
    ]
    async with launch(config=keyless()) as harness:
        client = local_client(harness.app)
        local = await harness.store.get_tenant_by_name("local")
        assert local is not None
        session = await harness.store.create_session(local.id, SessionConfig(), events=working)
        headers = {"Origin": origin}

        read = await client.get("/v1/sessions", headers=headers)
        cancel = await client.post(f"/v1/sessions/{session.id}/cancel", headers=headers)
        preflight = await client.options(
            "/v1/sessions", headers={**headers, "Access-Control-Request-Method": "POST"}
        )

        for response in (read, cancel, preflight):
            assert response.status_code == 403
            assert response.json()["error"]["kind"] == "cross_origin"
            assert "access-control-allow-origin" not in response.headers
        assert len(await harness.log(session.id)) == 4  # the cancel was not recorded


async def test_a_configured_cors_origin_is_let_in_by_a_keyless_server() -> None:
    config = keyless(cors_origins=("https://app.example",))
    async with launch(config=config) as harness:
        client = local_client(harness.app)

        allowed = await client.get("/v1/sessions", headers={"Origin": "https://app.example"})
        other = await client.get("/v1/sessions", headers={"Origin": "https://evil.example"})

    assert allowed.status_code == 200
    assert allowed.headers["access-control-allow-origin"] == "https://app.example"
    assert other.status_code == 403


async def test_allowing_any_host_still_refuses_another_origin() -> None:
    async with launch(config=keyless(allowed_hosts=())) as harness:
        client = client_for(harness.app, None, base_url="http://box.internal:8642")

        plain = await client.get("/v1/sessions")
        own_page = await client.get("/v1/sessions", headers={"Origin": "http://box.internal:8642"})
        cross_site = await client.get("/v1/sessions", headers={"Origin": "https://evil.example"})

    assert (plain.status_code, own_page.status_code, cross_site.status_code) == (200, 200, 403)


async def test_a_server_with_keys_is_not_restricted(harness: Harness) -> None:
    """A page of another site holds no key, so the key is the check; CORS decides whether a
    browser shows such a page the answer."""
    headers = {"Host": "attacker.example", "Origin": "https://evil.example"}

    response = await harness.client.get("/v1/sessions", headers=headers)
    without_key = await client_for(harness.app, None).get("/v1/sessions", headers=headers)

    assert response.status_code == 200
    assert "access-control-allow-origin" not in response.headers
    assert without_key.status_code == 401


# ---- the published deployment


def test_the_compose_file_publishes_the_port_on_this_machine_only() -> None:
    """What the next test reasons from. The image listens on every address of its container,
    and the compose file publishes that port on the host's loopback address."""
    assert '- "127.0.0.1:${HTTP_PORT:-8642}:8642"' in COMPOSE.read_text()
    assert "SINGLETREE_HOST=0.0.0.0" in DOCKERFILE.read_text()
    assert "http://127.0.0.1:" in DOCKERFILE.read_text()  # the image's own health check
    assert "/healthz" in DOCKERFILE.read_text()


@pytest.mark.parametrize("auth", ["api_key", "none"])
async def test_the_compose_deployment_answers_a_browser_on_its_host(
    monkeypatch: pytest.MonkeyPatch, auth: str
) -> None:
    """A browser on the host opens http://127.0.0.1:8642 or http://localhost:8642 and sends
    that as Host and Origin. The compose file sets no `auth`, so keys are asked for and no
    host is refused; were it set to "none", the same browser would still be let in, while
    another container calling the service by its name would not."""
    monkeypatch.setenv("SINGLETREE_HOST", "0.0.0.0")
    monkeypatch.setenv("SINGLETREE_AUTH", auth)
    config = load_config(None).model_copy(update={"role": "api"})

    async with launch(config=config) as harness:
        secret = harness.secret if auth == "api_key" else None
        for address in ("127.0.0.1:8642", "localhost:8642"):
            browser = client_for(harness.app, secret, base_url=f"http://{address}")
            page = await browser.get("/")
            created = await browser.post("/v1/sessions", headers={"Origin": f"http://{address}"})
            assert (page.status_code, created.status_code) == (200, 201)
        by_service_name = client_for(harness.app, secret, base_url="http://singletree:8642")
        health = await by_service_name.get("/healthz")
        api = await by_service_name.get("/v1/sessions")

    assert health.status_code == 200
    assert api.status_code == (200 if auth == "api_key" else 421)
