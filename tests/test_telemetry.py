"""Trace correlation must survive the SQL queue without carrying business data."""

import unittest
from unittest.mock import patch
from uuid import uuid4

from archguard import telemetry

try:
    from infra.observability.gpu import Utilization
    from opentelemetry.sdk.trace.export import SpanExportResult
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from prometheus_client import CollectorRegistry, generate_latest

    from archguard._monitor import Monitor, _LocalExporter
except ModuleNotFoundError as exc:
    if exc.name is None or exc.name.partition(".")[0] not in {"opentelemetry", "prometheus_client"}:
        raise
    raise unittest.SkipTest("Requires the API image") from exc


class TelemetryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.api = Monitor("api", InMemorySpanExporter())
        self.exporter = InMemorySpanExporter()
        self.worker = Monitor("worker", self.exporter)
        self.addCleanup(self.api.provider.shutdown)
        self.addCleanup(self.worker.provider.shutdown)

    def test_api_worker_transit_and_bounded_dimensions(self) -> None:
        submission = uuid4()
        with (
            patch.object(telemetry, "_monitor", self.api),
            telemetry.admission(submission.int) as request,
        ):
            request.http_status(202)
        self.assertRegex(request.parent or "", f"^00-{submission.hex}-[0-9a-f]{{16}}-0[13]$")
        with patch.object(telemetry, "_monitor", self.worker):
            with telemetry.execution(request.parent, 2, 0.125) as job:
                with telemetry.step("verify") as check:
                    check.outcome("retry")
                with telemetry.step("generate"):
                    telemetry.tokens(17, 0.5, measured=True)
                    telemetry.tokens(9999, 0.5, measured=True)
                    telemetry.tokens(12, float("nan"), measured=False)
                with telemetry.step("private"):
                    pass
                job.outcome("done")
            with telemetry.step("guard"):
                pass
        self.worker.provider.force_flush()
        spans = {s.name: s for s in self.exporter.get_finished_spans()}
        self.assertEqual(set(spans), {"queue", "execute", "verify", "generate"})
        for name, span in spans.items():
            assert span.context and span.parent and span.attributes and request.parent
            self.assertEqual(span.context.trace_id, submission.int)
            if name == "queue":
                self.assertEqual(span.parent.span_id, int(request.parent.split("-")[2], 16))
            else:
                parent = spans["queue" if name == "execute" else "execute"].context
                assert parent
                self.assertEqual(span.parent.span_id, parent.span_id)
            self.assertEqual(set(span.attributes), {"outcome", "attempt"})
            self.assertEqual(span.attributes["attempt"], 2)
            self.assertEqual(dict(span.resource.attributes), {"service.name": "archguard-worker"})
        metrics = generate_latest(self.worker.registry).decode()
        self.assertIn('archguard_retries_total{kind="lease"} 1.0', metrics)
        self.assertIn('archguard_retries_total{kind="retrieval"} 1.0', metrics)
        self.assertIn("archguard_queue_seconds_sum 0.125", metrics)
        self.assertIn('archguard_generation_tokens_total{timing="decode"} 17.0', metrics)
        self.assertIn('archguard_generation_tokens_total{timing="request"} 0.0', metrics)
        self.assertNotIn(submission.hex, metrics)
        self.assertNotIn("private", metrics)

    def test_exception_is_neither_a_tag_nor_an_event(self) -> None:
        marker = "sensitive-task"
        with patch.object(telemetry, "_monitor", self.worker):
            with self.assertRaisesRegex(RuntimeError, marker), telemetry.execution(None, 1, 0):
                with telemetry.step("parse") as span:
                    span.outcome(marker)
                    raise RuntimeError(marker)
            telemetry.discard(None, 0, float("nan"), "stale")
        self.worker.provider.force_flush()
        spans = self.exporter.get_finished_spans()
        self.assertEqual([s.name for s in spans], ["queue", "parse", "execute", "queue"])
        for s in spans:
            self.assertFalse(s.events or s.links or s.status.description)
            self.assertNotIn(marker, s.to_json())
        self.assertFalse(spans[1].status.is_ok)
        metrics = generate_latest(self.worker.registry)
        self.assertNotIn(marker.encode(), metrics)
        self.assertIn(b'archguard_reviews_total{outcome="stale"} 1.0', metrics)
        self.assertIn(b"archguard_execution_seconds_count 1.0", metrics)

    def test_replay_does_not_change_subsequent_requests(self) -> None:
        with patch.object(telemetry, "_monitor", self.api):
            with telemetry.admission(uuid4().int) as request:
                telemetry.replayed()
                request.http_status(200)
            with telemetry.admission(uuid4().int) as fresh:
                fresh.http_status(202)
            with telemetry.admission(uuid4().int) as rejected:
                rejected.http_status(422)
        self.assertEqual(
            (request.result, fresh.result, rejected.result), ("replayed", "accepted", "rejected")
        )

    def test_disabled_has_no_traceparent_or_http(self) -> None:
        with patch.object(telemetry, "_monitor", None), patch.dict("os.environ", {}, clear=True):
            telemetry.start("api")
            with telemetry.admission(uuid4().int) as request:
                self.assertIsNone(request.parent)

    def test_export_failure_is_counted_without_following_redirects(self) -> None:
        registry = CollectorRegistry()
        exporter = _LocalExporter(registry)
        with patch("archguard._monitor.HTTPConnection") as client:
            conn = client.return_value
            conn.getresponse.return_value.status = 302
            self.assertEqual(exporter.export([]), SpanExportResult.FAILURE)
            conn.request.side_effect = TimeoutError()
            self.assertEqual(exporter.export([]), SpanExportResult.FAILURE)
            self.assertEqual(conn.request.call_count, 2)
            client.assert_called_with("collector", 4318, timeout=2)
        self.assertEqual(registry.get_sample_value("archguard_export_failures_total"), 2)

    def test_gpu_emits_only_a_valid_single_device_sample(self) -> None:
        with patch("infra.observability.gpu.subprocess.run") as run:
            for output in (b"N/A", b"30\n50", b"-1", b"101"):
                run.return_value.stdout = output
                self.assertFalse(list(Utilization().collect()))
            run.return_value.stdout = b"43\n"
            (metric,) = Utilization().collect()
            self.assertEqual(metric.samples[0].value, 0.43)
            self.assertFalse(metric.samples[0].labels)
            run.side_effect = FileNotFoundError()
            self.assertFalse(list(Utilization().collect()))
