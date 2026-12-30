import json
import unittest
from pathlib import Path

from tests.agent.compare import comparison, validate_observations
from tests.demo.gpu import check_traces, read

SERVING = Path(__file__).resolve().parents[2] / "docs/results/serving"


class GPUArchiveTests(unittest.TestCase):
    def test_native_timeout_keeps_short_observations_but_fails_comparison(self) -> None:
        native = read(SERVING / "t4/awq.json")
        validate_observations(native, "vllm")
        with self.assertRaisesRegex(ValueError, "issues"):
            comparison(read(SERVING / "gguf.json"), native)
        native["windows"][0]["requests"][0]["tokens"] += 1
        with self.assertRaises(ValueError):
            validate_observations(native, "vllm")

    def test_trace_requires_full_retry_and_nested_generation(self) -> None:
        traces = json.loads((SERVING / "t4/traces.json").read_text())
        check_traces(traces)
        retry = next(s for s in traces[0]["spans"] if s["outcome"] == "retry")
        retry["outcome"] = "ok"
        with self.assertRaisesRegex(ValueError, "retrieval"):
            check_traces(traces)
        retry["outcome"] = "retry"
        steps = traces[1]["spans"]
        generation = next(s for s in steps if s["name"] == "generate")
        generation["duration_ns"] = next(s["duration_ns"] for s in steps if s["name"] == "execute")
        with self.assertRaisesRegex(ValueError, "outside execution"):
            check_traces(traces)
