import json
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.agent import engine_probe as probe
from tests.agent.serving import excerpts, settings, summary


class ServingTests(unittest.TestCase):
    def test_saved_cpu_windows_reproduce_the_summary(self) -> None:
        source = Path(__file__).resolve().parents[2] / "docs/results/serving/gguf.json"
        report = json.loads(source.read_text())
        self.assertEqual(report["profile"], "gguf")
        self.assertEqual(report["issues"], [])
        self.assertEqual(report["summary"], summary(report["windows"]))
        self.assertEqual([w["clients"] for w in report["windows"]], [1, 2] * report["rounds"])
        for row in report["windows"]:
            count = sum(r["tokens"] for r in row["requests"])
            self.assertEqual(len(row["requests"]), row["clients"])
            self.assertEqual(count, row["measured_tokens"])
            self.assertEqual(round(count / row["decode_seconds"], 3), row["decode_tok_s"])
            self.assertAlmostEqual(
                count * 1000 / row["elapsed_ms"], row["total_tok_s"], delta=0.001
            )
            if row["clients"] == 2:
                self.assertGreater(row["overlap_ms"], 0)

    def test_metrics_require_matching_request_and_token_counts(self) -> None:
        raw = b"""
# TYPE vllm:request_generation_tokens histogram
vllm:request_decode_time_seconds_count{model_name="archguard"} 3
vllm:request_decode_time_seconds_sum{model_name="archguard"} 2.5
vllm:request_generation_tokens_sum{model_name="archguard"} 140
vllm:request_generation_tokens_bucket{le="+Inf"} 140
vllm:kv_cache_usage_perc 0.125
vllm:num_requests_running 2
"""
        data = probe.counters(raw)
        before = {
            probe.DECODE + "_count": 1.0,
            probe.DECODE + "_sum": 0.5,
            probe.TOKENS + "_sum": 38.0,
        }
        self.assertEqual(probe.decode_rate(before, data, 2, 102), 50)
        self.assertIsNone(probe.decode_rate(before, data, 2, 101))
        self.assertIsNone(probe.decode_rate(before, data, 1, 102))
        self.assertIsNone(probe.decode_rate(data, {}, 2, 102))
        self.assertEqual(data[probe.CACHE], 0.125)
        self.assertEqual(data[probe.RUNNING], 2)
        with self.assertRaises(ValueError):
            probe.counters(b"vllm:request_decode_time_seconds_sum NaN")

    def test_artifacts_exclude_prompts_and_unrelated_log_fields(self) -> None:
        log = "unrelated name GPU KV cache size: 12,567 tokens file.txt\n"
        log += "Maximum concurrency for 4,096 tokens per request: 3.17x details\n"
        log += "Avg generation throughput: 21.3 tokens/s trace\n"
        self.assertEqual(
            excerpts(log),
            [
                "GPU KV cache size: 12,567 tokens",
                "Maximum concurrency for 4,096 tokens per request: 3.17x",
                "Avg generation throughput: 21.3 tokens/s",
            ],
        )
        reply = json.dumps(
            {
                "usage": {"completion_tokens": 12},
                "timings": {"predicted_n": 12, "predicted_ms": 600},
                "choices": [{"finish_reason": "stop", "message": {"content": "private"}}],
            }
        ).encode()
        with patch.object(probe, "request", return_value=reply):
            windows = [probe.window(b"private", False, n) for n in (1, 2)]
        self.assertNotIn("private", json.dumps(windows))
        self.assertEqual(summary(windows)[1]["median_decode_tok_s"], 20.0)

    def test_mixed_gpu_traffic_is_not_reported_as_decode_rate(self) -> None:
        cfg = [
            "--max-model-len",
            "4096",
            "--max-num-seqs",
            "2",
            "--gpu-memory-utilization",
            "0.85",
            "--quantization",
            "awq",
            "--dtype",
            "half",
        ]
        self.assertEqual(settings("vllm", cfg)["--max-num-seqs"], "2")
        for invalid in [cfg[:-1], cfg + ["--max-num-seqs", "4"], cfg[:1] + ["8192"] + cfg[2:]]:
            with self.assertRaises(ValueError):
                settings("vllm", invalid)
        reply = b'{"choices":[{"finish_reason":"stop"}],"usage":{"completion_tokens":21}}'
        with (
            patch.object(probe, "request", side_effect=[b"", reply, b""] + [b""] * 10),
            patch("tests.agent.engine_probe.time.sleep"),
        ):
            self.assertIsNone(probe.window(b"", True, 1)["decode_tok_s"])
