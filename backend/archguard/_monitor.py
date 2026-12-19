"""Private OTel provider and process-local Prometheus registry for a single server."""

import math
import socket
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from http.client import HTTPConnection, HTTPException

from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, SpanLimits, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter, SpanExportResult
from opentelemetry.sdk.trace.id_generator import RandomIdGenerator
from opentelemetry.sdk.trace.sampling import ALWAYS_ON
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from prometheus_client import CollectorRegistry, Counter, Histogram, start_http_server

from .telemetry import ADMISSIONS, RESULTS, STEPS, Span

_BUCKETS = (
    0.001,
    0.005,
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1,
    2.5,
    5,
    10,
    20,
    30,
    60,
    90,
    120,
    math.inf,
)
_request_id: ContextVar[int] = ContextVar("archguard_trace_id", default=0)
# LangGraph propagates this context to its step runners. One wall-clock anchor
# per attempt keeps every local span on the same timeline across clock steps.
_unix_offset: ContextVar[int | None] = ContextVar("archguard_unix_offset", default=None)
_propagator = TraceContextTextMapPropagator()


class _RequestIds(RandomIdGenerator):
    def generate_trace_id(self) -> int:
        # Use the API's own random UUID, never a request header.
        return _request_id.get() or super().generate_trace_id()


class _LocalExporter(SpanExporter):
    """One bounded OTLP/HTTP send per batch, no proxy, redirects, body logging or remote fallback."""

    def __init__(self, registry: CollectorRegistry) -> None:
        self.failed = Counter("archguard_export_failures", "Failed OTLP batches", registry=registry)

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        connection = HTTPConnection("collector", 4318, timeout=2)
        try:
            payload = encode_spans(spans).SerializeToString()
            connection.request(
                "POST", "/v1/traces", payload, {"Content-Type": "application/x-protobuf"}
            )
            if connection.getresponse().status == 200:
                return SpanExportResult.SUCCESS
        except (HTTPException, OSError, ValueError):
            pass
        finally:
            connection.close()
        self.failed.inc()
        return SpanExportResult.FAILURE


def _link(span: trace.Span) -> str:
    headers: dict[str, str] = {}
    _propagator.inject(headers, context=trace.set_span_in_context(span))
    return headers["traceparent"]


def _parent(value: str | None) -> Context:
    return _propagator.extract({"traceparent": value}, context=Context()) if value else Context()


class Monitor:
    def __init__(self, service: str, exporter: SpanExporter | None = None) -> None:
        if service not in {"api", "worker"}:
            raise ValueError("Invalid telemetry service")
        self.service = service
        reg = self.registry = CollectorRegistry()
        self.provider = TracerProvider(
            resource=Resource({"service.name": "archguard-" + service}),
            sampler=ALWAYS_ON,
            id_generator=_RequestIds(),
            span_limits=SpanLimits(max_attributes=2, max_events=0, max_links=0),
        )
        self.provider.add_span_processor(
            BatchSpanProcessor(
                exporter or _LocalExporter(reg),
                schedule_delay_millis=500,
                max_queue_size=2048,
                max_export_batch_size=256,
            )
        )
        self.tracer = self.provider.get_tracer("archguard")
        if service == "api":
            self.requests = Counter(
                "archguard_http_requests", "Review submissions", ("outcome",), registry=reg
            )
            for outcome in ADMISSIONS:
                self.requests.labels(outcome)
            return
        self.reviews = Counter(
            "archguard_reviews", "Completed or interrupted attempts", ("outcome",), registry=reg
        )
        self.retries = Counter(
            "archguard_retries", "Additional search or lease attempts", ("kind",), registry=reg
        )
        self.wait = Histogram(
            "archguard_queue_seconds", "Ready to worker claim", buckets=_BUCKETS, registry=reg
        )
        self.execution = Histogram(
            "archguard_execution_seconds",
            "Claimed review execution",
            buckets=_BUCKETS,
            registry=reg,
        )
        self.steps = Histogram(
            "archguard_step_seconds",
            "Agent node duration",
            ("step", "outcome"),
            buckets=_BUCKETS,
            registry=reg,
        )
        self.generated = Counter(
            "archguard_generation_tokens", "Generated tokens", ("timing",), registry=reg
        )
        self.elapsed = Counter(
            "archguard_generation_seconds", "Measured generation time", ("timing",), registry=reg
        )
        for outcome in RESULTS:
            self.reviews.labels(outcome)
        for kind in ("retrieval", "lease"):
            self.retries.labels(kind)
        for timing in ("decode", "request"):
            self.generated.labels(timing)
            self.elapsed.labels(timing)
        for step in STEPS:
            self.steps.labels(step, "ok")
            self.steps.labels(step, "error")
        self.steps.labels("generate", "fallback")
        self.steps.labels("verify", "retry")

    def serve(self) -> None:
        # A distinct alias resolves to this container on the internal telemetry bridge only.
        host = socket.gethostbyname("telemetry-" + self.service)
        start_http_server(9464, addr=host, registry=self.registry)

    def tokens(self, count: int, seconds: float, timing: str) -> None:
        self.generated.labels(timing).inc(count)
        self.elapsed.labels(timing).inc(seconds)

    def queue(self, parent: str | None, attempt: int, seconds: float, outcome: str) -> str:
        end = time.time_ns()
        span = self.tracer.start_span(
            "queue", context=_parent(parent), start_time=max(1, end - int(seconds * 1e9))
        )
        span.set_attribute("outcome", outcome)
        if attempt in (1, 2):
            span.set_attribute("attempt", attempt)
        span.end(end_time=end)
        self.wait.observe(seconds)
        if outcome != "ok":
            self.reviews.labels(outcome).inc()
        elif attempt == 2:
            self.retries.labels("lease").inc()
        return _link(span)

    @contextmanager
    def interval(
        self,
        name: str,
        state: Span,
        *,
        parent: str | None = None,
        attempt: int = 0,
        trace_id: int = 0,
    ) -> Iterator[None]:
        started = time.monotonic_ns()
        root = name in ("review", "execute")
        offset = None if root else _unix_offset.get()
        if offset is None:
            offset = time.time_ns() - started
        context = _parent(parent) if root else None
        token = _request_id.set(trace_id)
        try:
            span = self.tracer.start_span(name, context=context, start_time=offset + started)
        finally:
            _request_id.reset(token)
        if name == "review":
            state.parent = _link(span)
        if attempt in (1, 2):
            span.set_attribute("attempt", attempt)
        anchor = _unix_offset.set(offset)
        try:
            with trace.use_span(span, record_exception=False, set_status_on_exception=False):
                yield
        finally:
            _unix_offset.reset(anchor)
            ended = time.monotonic_ns()
            elapsed = (ended - started) / 1e9
            result = state.result
            span.set_attribute("outcome", result)
            if result in {"error", "failed", "lost", "fallback"}:
                span.set_status(trace.StatusCode.ERROR)
            span.end(end_time=offset + ended)
            if name == "review":
                self.requests.labels(result).inc()
            elif name == "execute":
                self.execution.observe(elapsed)
                self.reviews.labels(result).inc()
            else:
                self.steps.labels(name, result).observe(elapsed)
                if name == "verify" and result == "retry":
                    self.retries.labels("retrieval").inc()
