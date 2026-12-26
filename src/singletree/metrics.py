"""Prometheus metrics of one server process."""

from __future__ import annotations

from collections.abc import Iterator

from prometheus_client import CollectorRegistry, Counter, Gauge, generate_latest
from prometheus_client.core import GaugeMetricFamily, Metric
from prometheus_client.registry import Collector
from pydantic import JsonValue

from singletree.protocols import InferenceScheduler


class Metrics:
    """The process's metrics in a registry of their own, so two apps never share counters."""

    def __init__(self, scheduler: InferenceScheduler) -> None:
        self.registry = CollectorRegistry()
        self.http_requests = Counter(
            "singletree_http_requests",
            "HTTP requests answered, by method, route template and status code.",
            ("method", "route", "status"),
            registry=self.registry,
        )
        self.stream_connections = Gauge(
            "singletree_stream_connections",
            "Event stream connections open right now.",
            registry=self.registry,
        )
        self.sessions_created = Counter(
            "singletree_sessions_created",
            "Sessions created, forks and imports included.",
            registry=self.registry,
        )
        self.messages_posted = Counter(
            "singletree_messages_posted",
            "User messages accepted.",
            registry=self.registry,
        )
        self.quota_refusals = Counter(
            "singletree_quota_refusals",
            "Messages sent after their tenant had used up its day, by what it used up.",
            ("quota",),
            registry=self.registry,
        )
        self.registry.register(_SchedulerCollector(scheduler))

    def render(self) -> bytes:
        """The Prometheus text exposition of every metric."""
        return generate_latest(self.registry)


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
