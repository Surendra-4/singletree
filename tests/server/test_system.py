from __future__ import annotations

import asyncio
import os
from pathlib import Path

import anyio.to_thread
import pytest

from singletree.config import EndpointConfig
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
from singletree.server import readiness, static
from singletree.store.memory import MemoryStore
from singletree.testing import NullModelClient, StaticModels

from .harness import Harness, api_config, client_for, launch, models


class HangingModelClient:
    async def capabilities(self) -> Capabilities:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    async def check(self) -> None:
        await asyncio.Event().wait()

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


async def test_readyz_reports_the_store_the_sandboxes_and_every_model(harness: Harness) -> None:
    response = await client_for(harness.app, None).get("/readyz")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ready",
        "checks": {"store": True, "sandbox": True, "model:default": True},
    }


async def test_readyz_is_503_while_a_model_does_not_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(readiness, "_PATIENCE_S", 0.01)
    registry = models({"fast": NullModelClient(), "stuck": HangingModelClient()})
    async with launch(registry=registry) as harness:
        response = await harness.client.get("/readyz")

    assert response.status_code == 503
    assert response.json() == {
        "status": "not_ready",
        "checks": {"store": True, "sandbox": True, "model:fast": True, "model:stuck": False},
    }


async def test_readyz_is_200_and_names_what_is_down_while_a_fallback_answers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(readiness, "_PATIENCE_S", 0.01)
    stuck = EndpointConfig(name="stuck", base_url="http://x", model="m", fallback="fast")
    fast = EndpointConfig(name="fast", base_url="http://x", model="m")
    registry = StaticModels(
        {"stuck": (stuck, HangingModelClient()), "fast": (fast, NullModelClient())}
    )
    async with launch(registry=registry) as harness:
        response = await harness.client.get("/readyz")
        metrics = (await harness.client.get("/metrics")).text

    assert response.status_code == 200
    assert response.json() == {
        "status": "ready",
        "checks": {"store": True, "sandbox": True, "model:stuck": False, "model:fast": True},
    }
    assert 'singletree_ready{check="model:stuck"} 0.0' in metrics


async def test_readyz_is_503_while_the_store_does_not_answer() -> None:
    async with launch(store=DownStore()) as harness:
        response = await harness.client.get("/readyz")

    assert response.status_code == 503
    assert response.json()["checks"] == {"store": False, "sandbox": True, "model:default": True}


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


async def test_the_page_is_revalidated_guarded_and_kept_out_of_search_indexes(ui: Path) -> None:
    async with launch() as harness:
        root = await client_for(harness.app, None).get("/")
        by_name = await harness.client.get("/index.html")

    for response in (root, by_name):
        assert response.status_code == 200
        assert response.text == "<!doctype html><title>Singletree</title>"
        assert response.headers["content-type"].startswith("text/html")
        assert response.headers["cache-control"] == "no-cache"
        assert response.headers["x-robots-tag"] == "noindex"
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


async def test_the_page_is_at_admin_as_it_is_at_the_root(ui: Path) -> None:
    """Whether the admin page is on or off: the page finds that out from the API."""
    async with launch() as harness:
        root = await client_for(harness.app, None).get("/")
        admin = await client_for(harness.app, None).get("/admin")
        held = {"If-None-Match": root.headers["etag"]}
        again = await client_for(harness.app, None).get("/admin", headers=held)

    assert (admin.status_code, admin.content) == (200, root.content)
    assert admin.headers["x-robots-tag"] == "noindex"
    for header in ("content-type", "cache-control", "content-security-policy", "etag"):
        assert admin.headers[header] == root.headers[header]
    assert (again.status_code, again.content) == (304, b"")


@pytest.mark.parametrize("path", ["/", "/favicon.svg", "/assets/app-3f9a1c.js"])
async def test_a_file_the_client_already_has_is_not_sent_again(ui: Path, path: str) -> None:
    async with launch() as harness:
        first = await harness.client.get(path)
        etag = first.headers["etag"]
        held = [etag, f"W/{etag}", f'"another", {etag}']
        again = [await harness.client.get(path, headers={"If-None-Match": h}) for h in held]

    for response in again:
        assert response.status_code == 304
        assert response.content == b""
        assert response.headers["etag"] == etag
        assert response.headers["cache-control"] == first.headers["cache-control"]


async def test_a_page_of_another_build_is_sent_even_when_its_size_and_date_are_the_same(
    ui: Path,
) -> None:
    page = ui / "index.html"
    async with launch() as harness:
        old = await harness.client.get("/")
        written = page.stat()
        page.write_text(old.text.replace("Singletree", "Doubletree"))
        os.utime(page, ns=(written.st_atime_ns, written.st_mtime_ns))
        new = await harness.client.get("/", headers={"If-None-Match": old.headers["etag"]})

    assert len(new.content) == len(old.content)
    assert new.status_code == 200
    assert "Doubletree" in new.text


@pytest.mark.parametrize(
    ("name", "media_type"),
    [
        ("theme.js", "text/javascript; charset=utf-8"),
        ("fonts/text.woff2", "font/woff2"),
        ("favicon.ico", "image/vnd.microsoft.icon"),
        ("icon.png", "image/png"),
        ("icon.svg", "image/svg+xml"),
        ("card.webp", "image/webp"),
        ("site.webmanifest", "application/manifest+json"),
        ("LICENSE", "application/octet-stream"),
    ],
)
async def test_every_file_of_the_build_is_served_with_its_type(
    ui: Path, name: str, media_type: str
) -> None:
    (ui / name).parent.mkdir(exist_ok=True)
    (ui / name).write_bytes(b"content")
    async with launch() as harness:
        response = await client_for(harness.app, None).get(f"/{name}")

    assert response.status_code == 200
    assert response.content == b"content"
    assert response.headers["content-type"] == media_type


@pytest.mark.parametrize(
    "path",
    [
        "/favicon.ico",
        "/assets/app-old.js",
        "/sessions/ses_123/files",
        "/assets",
        "/v1/no",
        "/admin/",
        "/admin/users",
        "/administrator",
        "/Admin",
    ],
)
async def test_a_path_that_names_no_file_is_not_found(ui: Path, path: str) -> None:
    async with launch() as harness:
        response = await harness.client.get(path)

    assert response.status_code == 404
    assert response.json()["error"]["kind"] == "not_found"


@pytest.mark.parametrize("path", ["n" * 300, "assets/" + "n" * 300, "/".join(["d" * 200] * 30)])
async def test_a_path_too_long_for_a_file_is_not_found_and_no_fault(
    ui: Path, path: str, caplog: pytest.LogCaptureFixture
) -> None:
    async with launch() as harness:
        response = await client_for(harness.app, None).get(f"/{path}")
        metrics = (await harness.client.get("/metrics")).text

    assert response.status_code == 404
    assert response.json()["error"]["kind"] == "not_found"
    assert not [record for record in caplog.records if record.exc_info]
    assert "singletree_unhandled_errors_total 0.0" in metrics.splitlines()


async def test_the_ui_route_leaves_the_other_routes_alone(ui: Path) -> None:
    async with launch(config=api_config(api_docs=True)) as harness:
        session_id = await harness.session()
        api = await harness.client.get(f"/v1/sessions/{session_id}")
        health = await harness.client.get("/healthz")
        docs = await harness.client.get("/openapi.json")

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
        assert response.status_code == 404
        assert "outside" not in response.text


async def test_search_engines_are_told_to_stay_away_with_or_without_a_ui(
    harness: Harness, ui: Path
) -> None:
    async with launch() as with_ui:
        for app in (harness.app, with_ui.app):
            response = await client_for(app, None).get("/robots.txt")

            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/plain")
            assert response.text == "User-agent: *\nDisallow: /\n"


async def test_no_cache_keeps_what_the_api_answers(harness: Harness) -> None:
    session_id = await harness.session()
    answers = [
        await harness.client.get(f"/v1/sessions/{session_id}"),
        await harness.client.get(f"/v1/sessions/{session_id}/export"),
        await harness.client.get("/v1/sessions/ses_missing"),
        await client_for(harness.app, None).get("/v1/sessions"),
    ]

    assert [answer.status_code for answer in answers] == [200, 200, 404, 401]
    assert all(answer.headers["cache-control"] == "no-store" for answer in answers)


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
    crashes = harness.runtime.metrics.worker_failures.labels("crash")
    assert crashes._value.get() == 1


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
