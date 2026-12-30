"""Regression cases for time windows, terminal outcomes and telemetry accounting."""

from __future__ import annotations

import unittest
from typing import Any
from unittest.mock import Mock, patch
from xml.etree import ElementTree

from tests.load.bench import decode_memory, request, spans
from tests.load.plot import draw, review_count
from tests.load.projects import validate_window
from tests.load.score import nearest, summarize, validate_attempts


def run_data() -> dict[str, Any]:
    def review(seq: int, mode: str) -> dict[str, Any]:
        return {
            "seq": seq,
            "start_us": seq * 1_000_000,
            "end_us": (seq + 1) * 1_000_000,
            "case": "P01",
            "client": seq % 2 + 1,
            "post_us": 4000,
            "polls": 4,
            "status": "done",
            "mode": mode,
            "review_us": 3000,
            "queue_us": 12000,
            "execute_us": 820000,
            "generate_us": 710000,
            "search_retries": 1,
            "lease_retries": 0,
        }

    return {
        "clients": 2,
        "window_us": 3_000_000,
        "sequence": ["P01"],
        "warmup": [{}, {}, {}],
        "counters": {
            "done": 3,
            "accepted": 3,
            "replayed": 0,
            "export_failures": 0,
            "decode_tokens": 100,
            "decode_seconds": 2.5,
            "request_tokens": 0,
            "request_seconds": 0,
        },
        "reviews": [
            review(0, "MODEL"),
            review(1, "TEMPLATE"),
            dict(review(2, "MODEL"), end_us=3_250_000),
        ],
        "memory": [
            {"at_us": 100000, "total_bytes": 8388608, "llm_bytes": 4194304, "worker_bytes": 2097152}
        ],
    }


class LoadTests(unittest.TestCase):
    def test_plot_only_contains_in_window_measurements(self) -> None:
        svg = ElementTree.fromstring(draw([run_data(), run_data()]))
        circles = svg.findall(".//{http://www.w3.org/2000/svg}circle")
        # Two in-window jobs per series and one legend symbol.
        self.assertEqual(len(circles), 5)
        self.assertIn("Один клиент · 2 проверки", "".join(svg.itertext()))
        self.assertEqual(review_count(121), "121 проверка")
        self.assertEqual(review_count(162), "162 проверки")
        self.assertEqual(review_count(112), "112 проверок")
        self.assertEqual(review_count(217), "217 проверок")

    def test_nearest_rank_includes_small_samples_without_interpolation(self) -> None:
        self.assertIsNone(nearest([], 95))
        self.assertEqual(nearest([4000, 1000, 2000, 3000], 50), 2)
        self.assertEqual(nearest(list(range(1000, 21000, 1000)), 95), 19)
        with self.assertRaises(ValueError):
            nearest([1], 101)

    def test_window_does_not_count_drain_polls_or_warmups(self) -> None:
        data = run_data()
        stats = summarize(data)
        self.assertEqual((stats["started"], stats["done"], stats["late_done"]), (3, 2, 1))
        self.assertEqual(stats["rps"], 0.666667)
        self.assertEqual(stats["drain_ms"], 250)
        self.assertEqual(stats["modes"]["MODEL"]["done"], 1)
        self.assertEqual(stats["modes"]["TEMPLATE"]["done"], 1)
        self.assertEqual(stats["durations"]["client"]["p95_ms"], 1000)
        self.assertEqual(stats["search_retries"], 2)
        self.assertEqual(stats["all_submissions"]["decode"]["tokens_per_second"], 40)
        self.assertIsNone(stats["all_submissions"]["request"]["tokens_per_second"])
        self.assertEqual(stats["sampled_peak_mib"]["total"], 8)
        data["reviews"][2]["end_us"] = data["window_us"]
        self.assertEqual(summarize(data)["done"], 3)

    def test_excludes_errors_and_timeouts_from_latency(self) -> None:
        data = run_data()
        data["reviews"][0]["status"] = "timeout"
        data["reviews"][1]["status"] = "error"
        data["counters"]["done"] = 1
        stats = summarize(data)
        self.assertEqual((stats["errors"], stats["timeouts"], stats["rps"]), (1, 1, 0))
        self.assertIsNone(stats["durations"]["client"]["p50_ms"])

    def test_rejects_counter_mismatch_and_invalid_timing(self) -> None:
        for field in ("replayed", "done"):
            data = run_data()
            data["counters"][field] += 1
            with self.assertRaises(ValueError):
                summarize(data)
        for key, value in (
            ("seq", 3),
            ("start_us", -1),
            ("case", "P09"),
            ("queue_us", -1),
            ("generate_us", 900000),
        ):
            data = run_data()
            data["reviews"][0][key] = value
            with self.assertRaises(ValueError):
                summarize(data)

    def test_binary_units(self) -> None:
        self.assertEqual(decode_memory("1.5GiB / 3GiB"), 1610612736)
        self.assertEqual(decode_memory("128MiB / 2GiB"), 134217728)
        self.assertEqual(decode_memory("0B / 0B"), 0)
        with self.assertRaises(ValueError):
            decode_memory("NaN")

    def test_only_first_done_completes_request(self) -> None:
        demo = Mock()
        demo.call.side_effect = [
            {"review_id": "one"},
            {"status": "RUNNING"},
            {
                "status": "DONE",
                "review_id": "one",
                "head_sha": "sample",
                "verdict": "BLOCK",
                "explanation_mode": "MODEL",
            },
        ]
        with patch("tests.load.bench.time.sleep"):
            result = request(demo, {"head_sha": "sample"}, "P01", 0, 1, 0)
        self.assertEqual((result["status"], result["polls"]), ("done", 2))
        self.assertEqual(demo.call.call_count, 3)
        demo.call.side_effect = TimeoutError("private")
        timed_out = request(demo, {}, "P01", 0, 1, 1)
        self.assertEqual(timed_out["status"], "timeout")
        self.assertNotIn("private", repr(timed_out))

    def test_new_windows_require_per_attempt_timing(self) -> None:
        data = run_data()
        with self.assertRaisesRegex(ValueError, "Missing attempts"):
            validate_window(data)
        for row in data["reviews"]:
            row["attempts"] = [
                dict(
                    attempt=1,
                    execute_ns=820000000,
                    generate_start_ns=100000000,
                    generate_end_ns=810000000,
                )
            ]
        validate_window(data)
        row = data["reviews"][-1]  # also verify a job drained outside the window
        row["attempts"][0].update(generate_start_ns=110000001, generate_end_ns=820000001)
        with self.assertRaisesRegex(ValueError, "outside"):
            validate_window(data)
        row["attempts"][0].update(generate_start_ns=110000000, generate_end_ns=819998999)
        with self.assertRaisesRegex(ValueError, "totals"):
            validate_window(data)

    def test_worker_retries_are_separate_from_search_retries(self) -> None:
        op = Mock()
        events: list[dict[str, Any]] = [
            {
                "name": name,
                "traceId": "t",
                "startTimeUnixNano": "10",
                "endTimeUnixNano": "1010",
                "attributes": [
                    {
                        "key": "outcome",
                        "value": {"stringValue": "retry" if name == "verify" else "ok"},
                    }
                ],
            }
            for name in ("review", "queue", "execute", "queue", "execute", "verify", "generate")
        ]
        for i, (event, parent) in enumerate(zip(events, (None, 0, 1, 0, 3, 4, 4), strict=True)):
            event["spanId"] = str(i)
            if parent is not None:
                event["parentSpanId"] = str(parent)
                event["attributes"].append(
                    {"key": "attempt", "value": {"intValue": "1" if i < 3 else "2"}}
                )
        op.get.return_value = {
            "result": {"resourceSpans": [{"scopeSpans": [{"spans": events[::-1]}]}]}
        }
        sample = spans(op, "t")
        self.assertEqual(
            (sample["queue_us"], sample["execute_us"], sample["generate_us"]), (2, 2, 1)
        )
        self.assertEqual((sample["lease_retries"], sample["search_retries"]), (1, 1))
        validate_attempts(dict(sample, mode="MODEL"))
        self.assertNotIn("spanId", repr(sample))
        with self.assertRaises(AssertionError):
            spans(op, "other")
        for change in (
            {"parentSpanId": "2"},  # the first attempt has identical timestamps
            {"startTimeUnixNano": "9"},
            {"endTimeUnixNano": "1011"},  # even 1 ns must be caught before rounding
            {"endTimeUnixNano": "9"},
            {"spanId": "3"},
        ):
            with self.subTest(change=change), patch.dict(events[-1], change):
                with self.assertRaises(AssertionError):
                    spans(op, "t")
