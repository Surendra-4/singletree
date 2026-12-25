"""What the deployment is and how it is doing: `/v1/meta`, health, readiness and metrics."""

from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST

from singletree import __version__
from singletree.config import EndpointConfig
from singletree.protocols import Capabilities, EventStore, ModelClient, ModelRegistry
from singletree.server.schemas import Meta, ModelInfo
from singletree.server.sessionconfig import default_config
from singletree.server.state import API_PREFIX, State, caller

logger = logging.getLogger(__name__)

api_router = APIRouter(prefix=API_PREFIX)
ops_router = APIRouter(include_in_schema=False)

_PROBE_TIMEOUT_S = 2.0


@api_router.get("/meta", dependencies=[Depends(caller)])
async def meta(state: State) -> Meta:
    runtime = state.runtime
    return Meta(
        version=__version__,
        models=tuple(
            _model_info(endpoint, capabilities)
            for endpoint, capabilities in await _probe_all(runtime.models)
        ),
        auth=runtime.config.auth,
        default_config=default_config(runtime.models, runtime.config.limits),
        limits=runtime.config.limits,
    )


@ops_router.get("/healthz")
async def healthz(state: State) -> JSONResponse:
    """Liveness. A worker loop that died leaves a process that accepts input nobody will
    process, so that counts as not alive."""
    worker_died = state.worker is not None and state.worker.done() and not state.draining.is_set()
    if worker_died:
        return JSONResponse({"status": "worker_stopped"}, status_code=503)
    return JSONResponse({"status": "ok"})


@ops_router.get("/readyz")
async def readyz(state: State) -> JSONResponse:
    """Ready when the store answers and every model endpoint answers its capability probe."""
    store_ok, probed = await asyncio.gather(
        _store_answers(state.runtime.store), _probe_all(state.runtime.models)
    )
    checks = {"store": store_ok} | {
        f"model:{endpoint.name}": capabilities is not None for endpoint, capabilities in probed
    }
    ready = all(checks.values())
    return JSONResponse(
        {"status": "ready" if ready else "not_ready", "checks": checks},
        status_code=200 if ready else 503,
    )


@ops_router.get("/metrics")
async def metrics(state: State) -> Response:
    return Response(state.metrics.render(), media_type=CONTENT_TYPE_LATEST)


def _model_info(endpoint: EndpointConfig, capabilities: Capabilities | None) -> ModelInfo:
    """The configuration wins where it says something; the server's own answer fills the rest."""
    backend: str = endpoint.backend
    if backend == "auto":
        backend = capabilities.backend if capabilities else "unknown"
    return ModelInfo(
        name=endpoint.name,
        model=endpoint.model,
        backend=backend,
        context_window=endpoint.context_window
        or (capabilities.context_window if capabilities else None),
        slots=endpoint.slots or (capabilities.slots if capabilities else None),
    )


async def _probe_all(models: ModelRegistry) -> list[tuple[EndpointConfig, Capabilities | None]]:
    endpoints = [models.get(name) for name in models.names()]
    probed = await asyncio.gather(*(_probe(endpoint, client) for endpoint, client in endpoints))
    return [
        (endpoint, capabilities)
        for (endpoint, _), capabilities in zip(endpoints, probed, strict=True)
    ]


async def _probe(endpoint: EndpointConfig, client: ModelClient) -> Capabilities | None:
    """The endpoint's capabilities, or None when it fails or is slow. Clients cache the answer,
    so only an endpoint that has never answered costs a request."""
    try:
        return await asyncio.wait_for(client.capabilities(), _PROBE_TIMEOUT_S)
    except Exception:
        logger.warning(
            "model endpoint did not answer the capability probe",
            extra={"endpoint": endpoint.name},
            exc_info=True,
        )
        return None


async def _store_answers(store: EventStore) -> bool:
    try:
        await asyncio.wait_for(store.get_tenant("readiness-probe"), _PROBE_TIMEOUT_S)
    except Exception:
        logger.warning("the store did not answer the readiness probe", exc_info=True)
        return False
    return True
