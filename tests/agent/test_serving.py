import contextlib
import io
import json
import unittest
from copy import deepcopy
from threading import Barrier
from typing import Any
from unittest.mock import patch

from infra.generation import PROFILES
from tests.agent import engine_probe as probe
from tests.agent.compare import CPU, comparison, main, validate
from tests.agent.serving import excerpts, measure, settings, summary


class ServingTests(unittest.TestCase):
    def test_saved_cpu_windows_reproduce_the_summary(self) -> None:
        report = json.loads(CPU.read_text())
        validate(report, "gguf")
        self.assertIn("gguf | 2 | 10", comparison(report))
        self.assertNotIn("vllm", comparison(report))

    def test_explicit_missing_gpu_data_cannot_pass_as_cpu_only(self) -> None:
        errors = io.StringIO()
        with (
            patch("sys.argv", ["compare", "vllm.json"]),
            patch("tests.agent.compare.Path.read_text", side_effect=[CPU.read_text(), "null"]),
            contextlib.redirect_stderr(errors),
            self.assertRaises(SystemExit) as failure,
        ):
            main()
        self.assertEqual(failure.exception.code, 2)
        self.assertIn("Expected a vLLM report", errors.getvalue())

    def test_changed_cpu_inputs_or_window_totals_stop_the_comparison(self) -> None:
        cpu = json.loads(CPU.read_text())
        for wrong in [
            {"prompt_sha256": "0" * 64},
            {"model_revision": "wrong"},
            {"rounds": 3},
            {"warmup": True},
            {"issues": ["overlap"]},
            {"probe_sha256": ""},
            {"summary": []},
        ]:
            with self.subTest(wrong=wrong), self.assertRaises(ValueError):
                comparison(cpu | wrong)
        for part in [
            "decode_tok_s",
            "decode_seconds",
            "measured_tokens",
            "total_tok_s",
            "overlap_ms",
            "elapsed_ms",
        ]:
            changed = deepcopy(cpu)
            changed["windows"][1][part] += 1
            changed["summary"] = summary(changed["windows"])
            with self.subTest(part=part), self.assertRaises(ValueError):
                comparison(changed)
        bad = deepcopy(cpu)
        bad["windows"][0]["requests"][0]["latency_ms"] = float("nan")
        with self.assertRaises(ValueError):
            comparison(bad)

    def test_pairing_requires_matching_rounds_observed_memory_and_a_single_capacity(self) -> None:
        # Arithmetic fixture, no Docker or device. Never save these numbers as GPU observations.
        cpu = json.loads(CPU.read_text())
        config = PROFILES["vllm"]
        gpu: dict[str, Any] = deepcopy(cpu)
        gpu.update(
            profile="vllm",
            model=config.model,
            model_revision=config.revision,
            image=config.image,
            settings={
                "--max-model-len": "4096",
                "--max-num-seqs": "2",
                "--gpu-memory-utilization": "0.85",
                "--quantization": "awq",
                "--dtype": "half",
            },
            gpu={"total_mib": 10, "samples_mib": [3, 7, 5], "peak_observed_mib": 7},
            vllm_log=["GPU KV cache size: 8,000 tokens"],
        )
        for window in gpu["windows"]:
            window["measured_tokens"] -= window["clients"]
            window["decode_tok_s"] = round(window["measured_tokens"] / window["decode_seconds"], 3)
            window.update(max_observed_running=None, max_observed_kv_fraction=None)
        gpu["summary"] = summary(gpu["windows"])
        report = comparison(cpu, gpu)
        self.assertIn("0 из 5", report)
        self.assertIn("нет отсчётов", report)
        gpu["windows"][1].update(max_observed_running=2, max_observed_kv_fraction=0.25)
        report = comparison(cpu, gpu)
        self.assertIn("1 из 5", report)
        self.assertIn("25,0%", report)
        long: dict[str, Any] = dict(
            clients=2,
            requests=[dict(tokens=384, prompt_tokens=3712, latency_ms=3000)] * 2,
            elapsed_ms=3000,
            overlap_ms=3000,
            total_tok_s=256,
            measured_tokens=766,
            decode_seconds=4.0,
            decode_tok_s=191.5,
            max_observed_running=2,
            max_observed_kv_fraction=0.9,
        )
        with_long = gpu | {"full_context": long}
        self.assertIn("90,0%", comparison(cpu, with_long))
        self.assertEqual(comparison(cpu, with_long).splitlines()[:6], report.splitlines()[:6])
        long["max_observed_running"] = 1
        self.assertIn("не подтверждена", comparison(cpu, with_long))
        long["requests"][0]["prompt_tokens"] = 3711
        with self.assertRaises(ValueError):
            comparison(cpu, with_long)
        for wrong in [
            {"vllm_log": []},
            {"vllm_log": gpu["vllm_log"] + ["GPU KV cache size: 12,300 tokens"]},
            {"gpu": gpu["gpu"] | {"peak_observed_mib": 9}},
            {"gpu": gpu["gpu"] | {"samples_mib": []}},
            {"rounds": 1, "windows": gpu["windows"][:2], "summary": summary(gpu["windows"][:2])},
        ]:
            with self.subTest(keys=wrong.keys()), self.assertRaises(ValueError):
                comparison(cpu, gpu | wrong)

    def test_full_context_probe_sends_two_exact_sequences_and_keeps_only_counts(self) -> None:
        reply = {
            "usage": {"prompt_tokens": 3712, "completion_tokens": 384},
            "choices": [{"finish_reason": "length", "text": "never export this"}],
        }
        barrier = Barrier(2, timeout=3)
        seen: list[int] = []

        def exchange(path: str, data: bytes | None = None) -> bytes:
            if path == "/metrics":
                if not seen:
                    return b""
                return (
                    b"vllm:request_generation_tokens_sum 768\n"
                    b"vllm:request_decode_time_seconds_count 2\n"
                    b"vllm:request_decode_time_seconds_sum 4\n"
                )
            self.assertEqual(path, "/v1/completions")
            assert data is not None
            body = json.loads(data)
            self.assertTrue(body["ignore_eos"])
            self.assertFalse(body["add_special_tokens"])
            self.assertEqual(len(body["prompt"]) + body["max_tokens"], 4096)
            seen.append(body["prompt"][0])
            barrier.wait()
            return json.dumps(reply).encode()

        with patch.object(probe, "request", side_effect=exchange):
            result = probe.window(None, True, 2)
        self.assertEqual(len(set(seen)), 2)
        self.assertEqual(result["measured_tokens"], 766)
        self.assertEqual(result["decode_tok_s"], 191.5)
        self.assertNotIn("never export this", json.dumps(result))
        self.assertNotIn('"prompt"', json.dumps(result))

    def test_full_context_requires_vllm_and_the_observed_token_counts(self) -> None:
        with patch("tests.agent.serving.container") as lookup, self.assertRaises(ValueError):
            measure("fixture", "gguf", 1, full_context=True)
        lookup.assert_not_called()
        with self.assertRaises(ValueError):
            probe.window(None, True, 1)
        truncated = {
            "usage": {"prompt_tokens": 3700, "completion_tokens": 384},
            "choices": [{"finish_reason": "length"}],
        }
        with patch.object(probe, "request", return_value=json.dumps(truncated).encode()):
            with self.assertRaisesRegex(ValueError, "Wrong length"):
                probe.window(None, True, 2)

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
        marlin = [v if v != "awq" else "awq_marlin" for v in cfg]
        self.assertEqual(settings("vllm", marlin)["--quantization"], "awq_marlin")
        for invalid in [
            cfg[:-1],
            cfg + ["--max-num-seqs", "4"],
            cfg[:1] + ["8192"] + cfg[2:],
            cfg + ["--quantization", "awq_marlin"],
            [v if v != "awq" else "gptq" for v in cfg],
        ]:
            with self.assertRaises(ValueError):
                settings("vllm", invalid)
        reply = b'{"choices":[{"finish_reason":"stop"}],"usage":{"completion_tokens":21}}'
        with (
            patch.object(probe, "request", side_effect=[b"", reply, b""] + [b""] * 10),
            patch("tests.agent.engine_probe.time.sleep"),
        ):
            self.assertIsNone(probe.window(b"", True, 1)["decode_tok_s"])
