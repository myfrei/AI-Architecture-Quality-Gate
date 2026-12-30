"""Reconcile the archived T4 measurements with the CPU control and Quiz benchmark."""

import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Any

from tests.agent.compare import comparison, gpu_notes, validate_observations
from tests.load.bench import CASES, POLL, TIMEOUT
from tests.load.plot import draw
from tests.load.score import calculate, require
from tests.observability.check_observability import SEARCH

Row = dict[str, Any]


def read(path: Path) -> Row:
    return dict(json.loads(path.read_text(encoding="utf-8")))


def lines(path: Path) -> list[Row]:
    return [json.loads(row) for row in path.read_text(encoding="utf-8").splitlines()]


def check_traces(traces: list[Row]) -> None:
    require([r["scope"] for r in traces] == ["FULL", "TEAM"], "Missing P01 traces")
    for trace, rounds in zip(traces, (2, 1), strict=True):
        steps = trace["spans"]
        path = ["review", "queue", "execute", "authorize", "parse"] + SEARCH * rounds
        path += ["decide", "generate", "guard"]
        require(trace["case"] == "P01" and [s["name"] for s in steps] == path, "Wrong agent path")
        require(
            [s["parent"] for s in steps]
            == [None, "review", "queue"] + ["execute"] * (len(path) - 3),
            "Wrong span parent",
        )
        outcomes = ["accepted", "ok", "done"] + ["ok"] * (len(path) - 3)
        if rounds == 2:
            outcomes[path.index("verify")] = "retry"
        require([s["outcome"] for s in steps] == outcomes, "Wrong retrieval or generation outcome")
        # Admission, queuing and worker execution are linked asynchronously.
        start = steps[2]["start_ns"]
        end = start + steps[2]["duration_ns"]
        for i, step in enumerate(steps):
            require(step["duration_ns"] >= 0, "Negative span duration")
            if i >= 3:
                require(
                    start <= step["start_ns"] and step["start_ns"] + step["duration_ns"] <= end,
                    "Step outside execution",
                )


def check_load(folder: Path, platform: Row, report: Row) -> None:
    load = folder / "load"
    stats = calculate(load)
    require(stats == read(load / "summary.json"), "T4 load summary changed")
    runs = [read(load / f"c{n}.json") for n in (1, 2)]
    require(draw(runs) == (load / "latency.svg").read_text(), "T4 latency chart changed")
    env = runs[0]["environment"]
    bench = Path(__file__).resolve().parents[1] / "load/bench.py"
    require(
        env["runtime_sha"] == platform["runtime_sha"]
        and env["harness_sha256"] == hashlib.sha256(bench.read_bytes()).hexdigest()
        and env["model"] == report["model"]
        and env["revision"] == report["model_revision"]
        and report["image"] == platform["serving_image"]
        and report["image"].endswith("@" + env["images"]["llm"]),
        "Different T4 software",
    )
    samples = lines(folder / "gpu-load.jsonl")
    for run in runs:
        require(
            run["window_us"] == 300_000_000
            and run["sequence"] == list(CASES)
            and run["poll_ms"] == int(POLL * 1000)
            and run["timeout_s"] == TIMEOUT
            and [r["case"] for r in run["warmup"]] == list(CASES[:3]),
            "Different T4 load protocol",
        )
        times = [s for s in samples if s["clients"] == run["clients"]]
        start = datetime.fromisoformat(run["started_at_utc"])
        last = -1.0
        for sample in times:
            delta = (datetime.fromisoformat(sample["utc"]) - start).total_seconds()
            require(
                last < delta < 300
                and delta >= 0
                and 0 <= sample["utilization_ratio"] <= 1
                and 0
                < sample["memory_used_bytes"]
                <= sample["memory_total_bytes"]
                == platform["total_mib"] * 2**20,
                "Invalid GPU scrape",
            )
            last = delta
        require(len(times) >= 2, "Missing T4 monitoring samples")


def verify(results: Path) -> None:
    folder = results / "serving"
    t4 = folder / "t4"
    cpu, gpu = read(folder / "gguf.json"), read(folder / "vllm.json")
    comparison(cpu, gpu)
    native = read(t4 / "awq.json")
    require(
        native["issues"] == ["Long requests failed: TimeoutError"]
        and "full_context" not in native
        and native["settings"]["--quantization"] == "awq"
        and gpu["settings"]["--quantization"] == "awq_marlin"
        and native["rounds"] == gpu["rounds"] == 5,
        "Missing AWQ control or unexpected timeout",
    )
    validate_observations(native, "vllm")
    gpu_notes(native)
    host = read(t4 / "platform.json")
    for run, filename in ((native, "awq-log.jsonl"), (gpu, "vllm-start.jsonl")):
        log = {s for row in lines(t4 / filename) for s in row["excerpts"]}
        require(
            set(run["vllm_log"]) <= log
            and run["gpu"]["device"] == host["gpu"]
            and run["gpu"]["total_mib"] == host["total_mib"]
            and all(w["max_observed_running"] == w["clients"] for w in run["windows"]),
            "T4 logs or concurrency disagree with observations",
        )
    full = gpu["full_context"]
    require(
        full["max_observed_running"] == 2 and 0 < full["max_observed_kv_fraction"] <= 1,
        "Concurrent full contexts not observed",
    )
    require((t4 / "gate.json").read_bytes() == (results / "gate.json").read_bytes(), "Quiz differs")
    check_traces(json.loads((t4 / "traces.json").read_text()))
    check_load(t4, host, gpu)
    print("T4 OK: AWQ timeout, Marlin, two full contexts, P01 traces, Quiz and API load")
