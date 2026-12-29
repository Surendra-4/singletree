"""Prometheus metrics of one server process.

Every metric is an attribute of `Metrics`, made in its constructor by one line, and whoever has
something to report uses it in one line: `metrics.model_calls.labels(endpoint, "ok").inc()`.

The metrics are served without a key, and every value of a label is a time series that is kept
for good. So a label only ever takes values from a fixed set or from the configuration: never
a tenant, a session, a path or anything else a caller chose. One label is wider: `tool` takes
the names of the tools of configured MCP servers, which come from the servers' own lists. A
server's `tools` list and its pin bound them (see docs/ARCHITECTURE.md).
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import TYPE_CHECKING

from prometheus_client import (
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    ProcessCollector,
    generate_latest,
)
from prometheus_client.core import GaugeMetricFamily, Metric
from prometheus_client.registry import Collector
from pydantic import JsonValue

if TYPE_CHECKING:  # `protocols` hands a Metrics to the engine, so it imports this module
    from singletree.protocols import InferenceScheduler

# Upper bounds of the histogram buckets, in seconds.
_REQUEST_S = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10)
_MODEL_S = (0.25, 0.5, 1, 2.5, 5, 10, 20, 40, 80, 160, 320, 640)
_FIRST_TOKEN_S = (0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 20, 40, 80, 160)
_TOOL_S = (0.01, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 15, 30, 60, 120, 300, 600)

# What can fail in a worker. `drive`: driving a session raised, and it is queued again; `loop`:
# sessions could not be claimed; `heartbeat`: a lease could not be extended; `settle`: a lease
# could not be given back; `crash`: the worker loop ended and this process drives nothing more.
WORKER_FAILURES = ("drive", "loop", "heartbeat", "settle", "crash")
# How a sign-in through the identity provider can end: `ok`, or the reason code the interface is
# sent back with (see server/signin.py).
SIGNIN_OUTCOMES = (
    "ok",
    "cancelled",
    "email_not_verified",
    "invalid_state",
    "invalid_token",
    "no_email",
    "not_allowed",
    "provider_error",
    "provider_unavailable",
    "rate_limited",
    "server_busy",
)
# How a sub-agent's work ended: with an answer, at its cap on steps, repeating itself, on a fault,
# for a message of the user, or with the run (stopped, or out of its budget).
DELEGATION_OUTCOMES = (
    "completed",
    "step_cap",
    "stalled",
    "failed",
    "interrupted",
    "cancelled",
    "budget_exhausted",
)


class Metrics:
    """The process's metrics in a registry of their own, so two apps never share counters."""

    def __init__(self) -> None:
        self.registry = CollectorRegistry()
        ProcessCollector(registry=self.registry)  # CPU, memory and file descriptors, on Linux

        self.http_requests = self._counter(
            "http_requests",
            "HTTP requests answered, by method, route template and status code.",
            "method",
            "route",
            "status",
        )
        self.http_request_seconds = self._histogram(
            "http_request_seconds",
            "Seconds until the answer to an HTTP request began. An event stream begins at once.",
            _REQUEST_S,
            "method",
            "route",
            "status_class",
        )
        self.unhandled_errors = self._counter(
            "unhandled_errors", "HTTP requests that failed for a fault in the server's own code."
        )
        self.stream_connections = self._gauge(
            "stream_connections", "Event stream connections open right now."
        )
        self.sessions_created = self._counter(
            "sessions_created", "Sessions created, forks and imports included."
        )
        self.messages_posted = self._counter("messages_posted", "User messages accepted.")
        self.quota_refusals = self._counter(
            "quota_refusals",
            "Messages sent after their tenant had used up its day, by what it used up.",
            "quota",
        )
        self.admin_signins = self._counter(
            "admin_signins",
            "Sign-ins to the admin page, by outcome: ok, refused (a link that is wrong, used or "
            "expired, or a person who is not an admin) or limited (refused, and too many were "
            "from its address).",
            "outcome",
        )
        for outcome in ("ok", "refused", "limited"):
            self.admin_signins.labels(outcome)
        self.signins = self._counter(
            "signins",
            "Sign-ins through the identity provider, by outcome: ok, or why one went no further.",
            "outcome",
        )
        for outcome in SIGNIN_OUTCOMES:
            self.signins.labels(outcome)

        self.model_calls = self._counter(
            "model_calls",
            "Requests to a model server, by outcome: ok, cancelled, or the kind of the fault.",
            "endpoint",
            "outcome",
        )
        self.model_call_seconds = self._histogram(
            "model_call_seconds", "Seconds a completed model call took.", _MODEL_S, "endpoint"
        )
        self.model_first_token_seconds = self._histogram(
            "model_first_token_seconds",
            "Seconds until a completed model call gave its first token.",
            _FIRST_TOKEN_S,
            "endpoint",
        )
        self.model_tokens = self._counter(
            "model_tokens",
            "Tokens of completed model calls: in (prompt, cached ones included) and out.",
            "endpoint",
            "direction",
        )
        self.delegations = self._counter(
            "delegations",
            f"Sub-agent delegations ended, by how: {', '.join(DELEGATION_OUTCOMES)}.",
            "outcome",
        )
        for outcome in DELEGATION_OUTCOMES:
            self.delegations.labels(outcome)
        self.tool_call_seconds = self._histogram(
            "tool_call_seconds", "Seconds a tool call took.", _TOOL_S, "tool"
        )
        self.tool_failures = self._counter(
            "tool_failures",
            "Tool calls that failed, by kind. Most kinds are the model's mistakes; "
            "sandbox_unavailable and tool_crashed are the server's.",
            "tool",
            "kind",
        )
        self.mcp_calls = self._counter(
            "mcp_calls",
            "Calls of MCP tools, by outcome: ok, tool_error, invalid_arguments, timeout, busy, "
            "unavailable or cancelled.",
            "server",
            "outcome",
        )
        self.mcp_connection_failures = self._counter(
            "mcp_connection_failures",
            "Connections to an MCP server that could not be made or did not last.",
            "server",
        )
        self.mcp_pin_mismatch = self._gauge(
            "mcp_pin_mismatch",
            "1 while the tools of an MCP server differ from its pin and are not offered.",
            "server",
        )
        self.runs = self._counter(
            "runs",
            "Runs ended, by status and by whether their completion checks passed (true, false, "
            "or none given).",
            "status",
            "verified",
        )
        self.worker_failures = self._counter(
            "worker_failures", f"Failures in a worker: {', '.join(WORKER_FAILURES)}.", "kind"
        )
        for kind in WORKER_FAILURES:  # an alert on an increase misses a series that starts at 1
            self.worker_failures.labels(kind)
        self.sessions_poisoned = self._counter(
            "sessions_poisoned", "Sessions parked because driving them failed again and again."
        )
        self.sandboxes_running = self._gauge(
            "sandboxes_running", "Sandboxes running now, over all server processes of the host."
        )
        self.sandboxes_max = self._gauge(
            "sandboxes_max", "Sandboxes that may run at once (sandbox.max_running)."
        )
        self.store_overloaded = self._counter(
            "store_overloaded", "Store operations given up because no connection came free."
        )
        self.ready = self._gauge(
            "ready", "Whether what a readiness check asks for answers, 1 or 0.", "check"
        )

    def expose(self, scheduler: InferenceScheduler) -> None:
        """Serve the scheduler's own numbers along with these."""
        self.registry.register(_SchedulerCollector(scheduler))

    def render(self) -> bytes:
        """The Prometheus text exposition of every metric."""
        return generate_latest(self.registry)

    def _counter(self, name: str, documentation: str, *labels: str) -> Counter:
        """Exported as `singletree_<name>_total`."""
        return Counter(f"singletree_{name}", documentation, labels, registry=self.registry)

    def _gauge(self, name: str, documentation: str, *labels: str) -> Gauge:
        return Gauge(f"singletree_{name}", documentation, labels, registry=self.registry)

    def _histogram(
        self, name: str, documentation: str, buckets: tuple[float, ...], *labels: str
    ) -> Histogram:
        return Histogram(
            f"singletree_{name}", documentation, labels, buckets=buckets, registry=self.registry
        )


class _SchedulerCollector(Collector):
    """Reads `scheduler.stats()` at scrape time.

    The stats are a nested JSON value whose shape belongs to the scheduler, so each number in it
    becomes one sample labelled with its dotted path, e.g. `stat="default.waiting"`. The
    metrics are served without a key, so the stats must name no tenant and no session.
    """

    def __init__(self, scheduler: InferenceScheduler) -> None:
        self._scheduler = scheduler

    def collect(self) -> Iterator[Metric]:
        family = GaugeMetricFamily(
            "singletree_scheduler_stat",
            "Numbers reported by the inference scheduler, by dotted path into its stats.",
            labels=("stat",),
        )
        for path, value in _numbers(self._scheduler.stats(), ""):
            family.add_metric((path,), value)
        yield family


def _numbers(value: JsonValue, path: str) -> Iterator[tuple[str, float]]:
    if isinstance(value, bool | int | float):
        yield path, float(value)
    elif isinstance(value, dict):
        for key, child in value.items():
            yield from _numbers(child, f"{path}.{key}" if path else key)
