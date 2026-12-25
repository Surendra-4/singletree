from __future__ import annotations

import asyncio
from pathlib import Path

import anyio.to_thread
import httpx
import pytest

from singletree.protocols import (
    Capabilities,
    EventStore,
    ModelRequest,
    ModelResult,
    Sandbox,
    SandboxBusy,
    SandboxUnavailable,
    Tenant,
)
from singletree.server import app as app_module
from singletree.server import static, system
from singletree.store.memory import MemoryStore
from singletree.testing import NullModelClient

from .harness import Harness, api_config, client_for, launch, models


class HangingModelClient:
    async def capabilities(self) -> Capabilities:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    async def complete(self, request: ModelRequest, *, on_delta: object = None) -> ModelResult:
        raise AssertionError("the server never calls the model")

    async def close(self) -> None:
        return None


class DownStore(MemoryStore):
    async def get_tenant(self, tenant_id: str) -> Tenant | None:
        raise ConnectionError("database is down")


class FakeWorker:
    """Stands in for `singletree.scheduler.Worker`, which the server only starts and stops."""

    instances: list[FakeWorker]

    def __init__(
        self, store: EventStore, *parts: object, worker_id: str, **settings: object
    ) -> None:
        self.store = store
        self.worker_id = worker_id
        self.running = False
        self.stopped_gracefully = False
        FakeWorker.instances.append(self)

    async def run(self, stop: asyncio.Event) -> None:
        self.running = True
        await stop.wait()
        self.running = False
        self.stopped_gracefully = True


class CrashingWorker(FakeWorker):
    async def run(self, stop: asyncio.Event) -> None:
        raise RuntimeError("the store went away")


@pytest.fixture
def fake_worker(monkeypatch: pytest.MonkeyPatch) -> type[FakeWorker]:
    FakeWorker.instances = []
    monkeypatch.setattr(app_module, "Worker", FakeWorker)
    return FakeWorker


@pytest.fixture
def ui(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A built UI: the app shell, a hashed asset and a file at the top level."""
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<!doctype html><title>Singletree</title>")
    (tmp_path / "assets" / "app-3f9a1c.js").write_text("console.log('ui')")
    (tmp_path / "favicon.svg").write_text("<svg/>")
    monkeypatch.setattr(static, "STATIC_DIR", tmp_path)
    return tmp_path


# ---- health, readiness, metrics


async def test_healthz_needs_no_key(harness: Harness) -> None:
    response = await client_for(harness.app, None).get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_readyz_reports_the_store_and_every_model(harness: Harness) -> None:
    response = await client_for(harness.app, None).get("/readyz")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ready",
        "checks": {"store": True, "model:default": True},
    }


async def test_readyz_is_503_while_a_model_does_not_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(system, "_PROBE_TIMEOUT_S", 0.01)
    registry = models({"fast": NullModelClient(), "stuck": HangingModelClient()})
    async with launch(registry=registry) as harness:
        response = await harness.client.get("/readyz")

    assert response.status_code == 503
    assert response.json() == {
        "status": "not_ready",
        "checks": {"store": True, "model:fast": True, "model:stuck": False},
    }


async def test_readyz_is_503_while_the_store_does_not_answer() -> None:
    async with launch(store=DownStore()) as harness:
        response = await harness.client.get("/readyz")

    assert response.status_code == 503
    assert response.json()["checks"] == {"store": False, "model:default": True}


async def test_metrics_count_requests_by_route_template(harness: Harness) -> None:
    first, second = await harness.session(), await harness.session()
    await harness.client.get(f"/v1/sessions/{first}")
    await harness.client.get(f"/v1/sessions/{second}")
    await harness.client.get("/v1/sessions/ses_missing")
    await harness.client.post("/v1/sessions", json={"title": "counted"})
    await harness.client.post(f"/v1/sessions/{first}/messages", json={"text": "hi"})
    await harness.client.post(f"/v1/sessions/{first}/fork", json={"at_seq": 1})
    await harness.client.get("/nowhere")

    response = await client_for(harness.app, None).get("/metrics")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    lines = response.text.splitlines()
    route = 'route="/v1/sessions/{session_id}"'
    assert f'singletree_http_requests_total{{method="GET",{route},status="200"}} 2.0' in lines
    assert f'singletree_http_requests_total{{method="GET",{route},status="404"}} 1.0' in lines
    assert (
        'singletree_http_requests_total{method="GET",route="unmatched",status="404"} 1.0' in lines
    )
    assert "singletree_sessions_created_total 2.0" in lines
    assert "singletree_messages_posted_total 1.0" in lines
    assert "singletree_stream_connections 0.0" in lines


async def test_made_up_methods_share_one_series(harness: Harness) -> None:
    for method in ("BREW", "WHEN", "PROPFIND"):
        await harness.client.request(method, "/v1/sessions")
        await harness.client.request(method, "/nowhere")

    lines = (await harness.client.get("/metrics")).text.splitlines()

    counted = [line for line in lines if line.startswith("singletree_http_requests_total{")]
    assert counted == [
        'singletree_http_requests_total{method="other",route="/v1/sessions",status="405"} 3.0',
        'singletree_http_requests_total{method="other",route="unmatched",status="404"} 3.0',
    ]


async def test_metrics_expose_the_scheduler_stats(harness: Harness) -> None:
    lines = (await harness.client.get("/metrics")).text.splitlines()

    assert 'singletree_scheduler_stat{stat="endpoints.default.slots"} 4.0' in lines
    assert 'singletree_scheduler_stat{stat="endpoints.default.running"} 1.0' in lines
    assert 'singletree_scheduler_stat{stat="endpoints.default.waiting"} 0.0' in lines
    assert 'singletree_scheduler_stat{stat="fair"} 1.0' in lines


# ---- errors, headers, CORS


async def test_errors_outside_the_routes_use_the_error_format(harness: Harness) -> None:
    missing = await harness.client.get("/v1/nothing/here")
    wrong_method = await harness.client.put("/v1/sessions")
    not_json = await harness.client.post(
        "/v1/sessions", content=b"{oops", headers={"Content-Type": "application/json"}
    )

    assert (missing.status_code, missing.json()["error"]["kind"]) == (404, "not_found")
    assert (wrong_method.status_code, wrong_method.json()["error"]["kind"]) == (
        405,
        "method_not_allowed",
    )
    assert (not_json.status_code, not_json.json()["error"]["kind"]) == (422, "invalid_request")
    for response in (missing, wrong_method, not_json):
        assert set(response.json()) == {"error"}
        assert set(response.json()["error"]) == {"kind", "message"}


async def test_a_sandbox_that_is_down_is_503_and_its_detail_stays_in_the_log(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def down(session_id: str, tenant_id: str) -> Sandbox:
        raise SandboxUnavailable("cannot connect to /var/run/docker.sock")

    monkeypatch.setattr(harness.sandboxes, "get", down)
    session_id = await harness.session()

    response = await harness.client.get(f"/v1/sessions/{session_id}/files")

    assert response.status_code == 503
    assert response.json() == {
        "error": {"kind": "sandbox_unavailable", "message": "the sandbox is not available"}
    }
    assert "docker.sock" in caplog.text


async def test_a_full_sandbox_pool_is_503_with_a_time_to_come_back(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def full(session_id: str, tenant_id: str) -> Sandbox:
        raise SandboxBusy

    monkeypatch.setattr(harness.sandboxes, "get", full)
    session_id = await harness.session()

    responses = [
        await harness.client.get(f"/v1/sessions/{session_id}/files"),
        await harness.client.get(f"/v1/sessions/{session_id}/files/content?path=a.txt"),
    ]

    for response in responses:
        assert response.status_code == 503
        assert response.json()["error"]["kind"] == "sandbox_busy"
        assert response.headers["retry-after"] == "5"
    assert [record for record in caplog.records if record.levelname == "ERROR"] == []


async def test_a_bug_is_500_in_the_error_format_and_says_nothing_of_itself(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(session_id: str, tenant_id: str) -> Sandbox:
        raise RuntimeError("a secret detail")

    monkeypatch.setattr(harness.sandboxes, "get", broken)
    session_id = await harness.session()
    transport = httpx.ASGITransport(app=harness.app, raise_app_exceptions=False)
    headers = {"Authorization": f"Bearer {harness.secret}"}

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get(f"/v1/sessions/{session_id}/files", headers=headers)

    assert response.status_code == 500
    assert response.json() == {
        "error": {"kind": "internal", "message": "the server failed to handle this request"}
    }


async def test_every_response_carries_the_security_headers(harness: Harness) -> None:
    for response in (
        await harness.client.get("/healthz"),
        await harness.client.get("/v1/sessions"),
        await harness.client.get("/v1/sessions/ses_missing"),
    ):
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["x-frame-options"] == "DENY"
        assert response.headers["referrer-policy"] == "no-referrer"


async def test_cors_allows_only_the_configured_origins() -> None:
    preflight = {
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "authorization,content-type,last-event-id",
    }
    async with launch(config=api_config(cors_origins=("https://app.example",))) as harness:
        allowed = await harness.client.options(
            "/v1/sessions", headers={"Origin": "https://app.example", **preflight}
        )
        refused = await harness.client.options(
            "/v1/sessions", headers={"Origin": "https://evil.example", **preflight}
        )
        simple = await harness.client.get("/v1/sessions", headers={"Origin": "https://app.example"})

    assert allowed.status_code == 200
    assert allowed.headers["access-control-allow-origin"] == "https://app.example"
    assert "access-control-allow-origin" not in refused.headers
    assert simple.headers["access-control-allow-origin"] == "https://app.example"
    assert "retry-after" in simple.headers["access-control-expose-headers"].lower()


async def test_without_configured_origins_there_are_no_cors_headers(harness: Harness) -> None:
    response = await harness.client.get("/v1/sessions", headers={"Origin": "https://app.example"})

    assert "access-control-allow-origin" not in response.headers


# ---- the root and the bundled UI


async def test_without_a_built_ui_the_root_points_to_the_api(harness: Harness) -> None:
    response = await client_for(harness.app, None).get("/")
    elsewhere = await harness.client.get("/settings")

    assert response.status_code == 200
    assert response.json()["api"] == "/v1"
    assert "docs" not in response.json()
    assert elsewhere.status_code == 404


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
async def test_the_api_reference_is_not_served_unless_configured(
    harness: Harness, path: str
) -> None:
    for client in (client_for(harness.app, None), harness.client):
        response = await client.get(path)

        assert response.status_code == 404
        assert response.json()["error"]["kind"] == "not_found"


async def test_the_api_reference_is_public_when_it_is_turned_on() -> None:
    async with launch(config=api_config(api_docs=True)) as harness:
        anonymous = client_for(harness.app, None)
        pages = [await anonymous.get(path) for path in ("/docs", "/redoc")]
        schema = await anonymous.get("/openapi.json")
        pointer = await anonymous.get("/")

    assert [page.status_code for page in pages] == [200, 200]
    assert all(page.headers["content-type"].startswith("text/html") for page in pages)
    assert all(page.headers["x-content-type-options"] == "nosniff" for page in pages)
    assert schema.json()["info"]["title"] == "Singletree"
    assert "/v1/sessions" in schema.json()["paths"]
    assert pointer.json()["docs"] == "/docs"


async def test_the_ui_shell_is_served_uncached_with_a_content_security_policy(ui: Path) -> None:
    async with launch() as harness:
        root = await client_for(harness.app, None).get("/")
        deep_link = await harness.client.get("/sessions/ses_123/files")
        by_name = await harness.client.get("/index.html")

    for response in (root, deep_link, by_name):
        assert response.status_code == 200
        assert response.text == "<!doctype html><title>Singletree</title>"
        assert response.headers["content-type"].startswith("text/html")
        assert response.headers["cache-control"] == "no-cache"
        assert "default-src 'self'" in response.headers["content-security-policy"]
        assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
        assert response.headers["x-content-type-options"] == "nosniff"


async def test_hashed_assets_are_cached_for_good_and_other_files_are_not(ui: Path) -> None:
    async with launch() as harness:
        asset = await harness.client.get("/assets/app-3f9a1c.js")
        favicon = await harness.client.get("/favicon.svg")

    assert asset.text == "console.log('ui')"
    assert asset.headers["cache-control"] == "public, max-age=31536000, immutable"
    assert "javascript" in asset.headers["content-type"]
    assert favicon.text == "<svg/>"
    assert favicon.headers["cache-control"] == "no-cache"


async def test_the_ui_fallback_never_answers_for_the_api_or_a_missing_asset(ui: Path) -> None:
    async with launch(config=api_config(api_docs=True)) as harness:
        session_id = await harness.session()
        missing_asset = await harness.client.get("/assets/app-old.js")
        unknown_api = await harness.client.get("/v1/nothing")
        api = await harness.client.get(f"/v1/sessions/{session_id}")
        health = await harness.client.get("/healthz")
        docs = await harness.client.get("/openapi.json")

    assert missing_asset.status_code == 404
    assert unknown_api.status_code == 404
    assert unknown_api.json()["error"]["kind"] == "not_found"
    assert api.json()["id"] == session_id
    assert health.json() == {"status": "ok"}
    assert docs.json()["info"]["title"] == "Singletree"


async def test_the_ui_route_serves_nothing_outside_its_directory(ui: Path, tmp_path: Path) -> None:
    secret = tmp_path.parent / f"{tmp_path.name}-secret.txt"
    secret.write_text("outside")
    (ui / "link.txt").symlink_to(secret)
    async with launch() as harness:
        via_symlink = await harness.client.get("/link.txt")
        via_dots = await harness.client.get(f"/%2e%2e/{secret.name}")
        via_null = await harness.client.get("/a%00b")

    for response in (via_symlink, via_dots, via_null):
        assert "outside" not in response.text
        assert response.text == "<!doctype html><title>Singletree</title>"


# ---- the worker and the runtime


async def test_role_all_runs_a_worker_and_stops_it_before_closing_the_runtime(
    fake_worker: type[FakeWorker],
) -> None:
    async with launch(config=api_config(role="all")) as harness:
        (worker,) = fake_worker.instances
        await asyncio.sleep(0)
        assert worker.running
        assert worker.store is harness.runtime.store
        assert worker.worker_id.startswith("wrk_")
        assert not harness.sandboxes.closed
        assert (await harness.client.get("/healthz")).status_code == 200

    assert worker.stopped_gracefully
    assert harness.sandboxes.closed


async def test_role_api_runs_no_worker_and_closes_the_runtime(
    fake_worker: type[FakeWorker],
) -> None:
    async with launch() as harness:
        assert fake_worker.instances == []

    assert harness.sandboxes.closed


async def test_role_worker_serves_health_and_metrics_but_no_api(
    fake_worker: type[FakeWorker],
) -> None:
    async with launch(config=api_config(role="worker")) as harness:
        assert len(fake_worker.instances) == 1
        assert (await harness.client.get("/healthz")).status_code == 200
        assert (await harness.client.get("/readyz")).status_code == 200
        assert (await harness.client.get("/metrics")).status_code == 200
        assert (await harness.client.get("/v1/sessions")).status_code == 404
        assert (await harness.client.get("/")).status_code == 404


async def test_a_crashed_worker_fails_the_health_check_and_the_shutdown(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    FakeWorker.instances = []
    monkeypatch.setattr(app_module, "Worker", CrashingWorker)

    running = launch(config=api_config(role="all"))
    harness = await running.__aenter__()
    for _ in range(2):  # one turn of the loop for the worker to crash, one for that to be logged
        await asyncio.sleep(0)
    response = await harness.client.get("/healthz")
    with pytest.raises(RuntimeError, match="the store went away"):
        await running.__aexit__(None, None, None)

    assert response.status_code == 503
    assert response.json() == {"status": "worker_stopped"}
    assert harness.sandboxes.closed
    assert "the worker loop crashed" in caplog.text


async def test_a_request_is_answered_without_a_worker_thread(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every request asks for the app state. Handing that to a thread costs each request a
    wait for the interpreter lock, which a busy event loop gives up slowly."""

    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("the request was handed to a worker thread")

    monkeypatch.setattr(anyio.to_thread, "run_sync", refuse)

    assert (await harness.client.get("/v1/sessions")).status_code == 200
    assert (await harness.client.get("/healthz")).status_code == 200
