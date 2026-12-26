"""Builds the ASGI app: routes, middleware, and the lifespan that owns the worker and runtime."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from functools import partial

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from singletree import __version__
from singletree.deletion import sweep_idle_sessions
from singletree.ids import new_id
from singletree.metrics import Metrics
from singletree.protocols import EventStore
from singletree.runtime import Runtime
from singletree.scheduler import Worker
from singletree.server import files, sessions, stream, system, transfer
from singletree.server.errors import install_error_handlers
from singletree.server.hostcheck import HostCheck, allowed_hosts
from singletree.server.middleware import (
    REQUEST_ID_HEADER,
    BodyLimit,
    RequestRecorder,
    SecurityHeaders,
    UnhandledErrors,
)
from singletree.server.ratelimit import RateLimiter
from singletree.server.readiness import Readiness
from singletree.server.state import FAILED_AUTH_PER_MINUTE, LOCAL_TENANT_NAME, AppState
from singletree.server.static import add_root_routes

logger = logging.getLogger(__name__)

# JSON may spend up to 12 bytes on one character (an escaped surrogate pair), so a message of
# the largest allowed length must fit; the rest is room for the other fields.
_BYTES_PER_MESSAGE_CHAR = 12
_BODY_OVERHEAD_BYTES = 64 * 1024


def create_app(runtime: Runtime) -> FastAPI:
    """The app for `runtime.config.role`: a worker-only process serves health and metrics but
    no API. The app's lifespan closes the runtime, so the caller hands it over for good."""
    config = runtime.config
    metrics = runtime.metrics
    metrics.expose(runtime.scheduler)
    metrics.sandboxes_max.set(config.sandbox.max_running)
    state = AppState(
        runtime=runtime,
        metrics=metrics,
        readiness=Readiness(runtime),
        limiter=RateLimiter(config.limits.requests_per_minute),
        failed_auth=RateLimiter(FAILED_AUTH_PER_MINUTE),
    )
    serves_api = config.role != "worker"

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        stop_worker = asyncio.Event()
        sweep: asyncio.Task[None] | None = None
        try:
            if serves_api and config.auth == "none":
                state.local_tenant_id = await _local_tenant_id(runtime.store)
            if config.role != "api":
                worker = Worker(
                    runtime.store,
                    runtime.bus,
                    runtime.engine,
                    worker_id=new_id("wrk"),
                    concurrency=config.worker_concurrency,
                    lease_s=config.lease_s,
                    metrics=metrics,
                )
                state.worker = asyncio.create_task(worker.run(stop_worker), name="worker")
                state.worker.add_done_callback(partial(_report_crash, metrics))
                if config.retention_days is not None:
                    sweep = asyncio.create_task(
                        sweep_idle_sessions(
                            runtime.store, runtime.sandboxes, retention_days=config.retention_days
                        ),
                        name="retention",
                    )
            yield
        finally:
            state.draining.set()
            try:
                if sweep is not None:
                    sweep.cancel()
                    await asyncio.wait({sweep})
                if state.worker is not None:
                    stop_worker.set()
                    await state.worker
            finally:
                await runtime.close()

    app = FastAPI(
        title="Singletree",
        version=__version__,
        lifespan=lifespan,
        docs_url="/docs" if config.api_docs else None,
        redoc_url="/redoc" if config.api_docs else None,
        openapi_url="/openapi.json" if config.api_docs else None,
    )
    app.state.singletree = state
    install_error_handlers(app)
    app.include_router(system.ops_router)
    if serves_api:
        for module in (transfer, sessions, stream, files):
            app.include_router(module.router)
        app.include_router(system.api_router)
        add_root_routes(app, api_docs=config.api_docs)

    # The middleware added last runs first.
    app.add_middleware(
        BodyLimit,
        default=config.limits.max_message_chars * _BYTES_PER_MESSAGE_CHAR + _BODY_OVERHEAD_BYTES,
        by_path={transfer.IMPORT_PATH: transfer.MAX_IMPORT_BYTES},
    )
    hosts = allowed_hosts(config)
    if hosts or config.auth == "none":
        app.add_middleware(
            HostCheck,
            hosts=hosts,
            same_origin=config.auth == "none",
            cors_origins=config.cors_origins,
        )
    # Inside those that add headers, so that the answer to a fault has them too.
    app.add_middleware(UnhandledErrors, metrics=metrics)
    app.add_middleware(SecurityHeaders)
    if config.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(config.cors_origins),
            allow_methods=["*"],
            allow_headers=["Authorization", "Content-Type", "Last-Event-ID"],
            expose_headers=["Retry-After", REQUEST_ID_HEADER],
        )
    app.add_middleware(RequestRecorder, metrics=metrics)
    return app


async def _local_tenant_id(store: EventStore) -> str:
    """The id of the built-in tenant, created on first start. Two processes that both create it
    still agree, because the store returns the oldest tenant of that name."""
    tenant = await store.get_tenant_by_name(LOCAL_TENANT_NAME)
    if tenant is None:
        created = await store.create_tenant(LOCAL_TENANT_NAME)
        tenant = await store.get_tenant_by_name(LOCAL_TENANT_NAME) or created
    return tenant.id


def _report_crash(metrics: Metrics, worker: asyncio.Task[None]) -> None:
    if not worker.cancelled() and worker.exception() is not None:
        logger.critical(
            "the worker loop crashed; queued sessions will not be processed",
            exc_info=worker.exception(),
        )
        metrics.worker_failures.labels("crash").inc()
