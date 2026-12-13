"""Offline consistency checks for a completed Quiz report. Requires no credentials."""

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any

from tests.evaluation.run import recalculate
from tests.load.bench import CASES, POLL, TIMEOUT
from tests.load.plot import draw
from tests.load.score import calculate, require
from tests.quality.score import score


def verify_contracts(checks: dict[str, Any]) -> None:
    expected = {"api", "agent", "document", "telemetry", "lifecycle", "recovery"}
    require(
        set(checks) == expected
        and all(item["passed"] is True and item["elapsed_ms"] >= 0 for item in checks.values()),
        "Missing or failed acceptance scenario",
    )
    blocked = dict(case="P01", verdict="BLOCK", mode="MODEL", paths=1)
    review = dict(verdict="REVIEW", mode="TEMPLATE", paths=0)
    require(
        checks["recovery"]["observations"]
        == {
            "baseline": blocked,
            "without_model": dict(blocked, mode="TEMPLATE"),
            "without_graph": [dict(review, case=c) for c in ("P01", "P07")],
            "restored": [blocked, dict(case="P07", verdict="PASS", mode="TEMPLATE", paths=0)],
        },
        "Unexpected recovery result",
    )


def verify(folder: Path) -> None:
    def read(name: str) -> dict[str, Any]:
        return dict(json.loads((folder / name).read_text(encoding="utf-8")))

    metrics = recalculate(folder / "evaluation")
    require(metrics == read("evaluation/metrics.json"), "Changed model metrics")
    manifest = read("evaluation/manifest.json")
    gate = read("gate.json")
    require(score(gate["raw"]) == gate["metrics"], "Changed gate metrics")
    require(not gate["metrics"]["failures"], "Gate acceptance failed")
    require(calculate(folder / "load") == read("load/summary.json"), "Changed load metrics")
    runs = [read(f"load/c{i}.json") for i in (1, 2)]
    env = runs[0]["environment"]
    harness = Path(__file__).with_name("load") / "bench.py"
    require(
        env["harness_sha256"] == hashlib.sha256(harness.read_bytes()).hexdigest(),
        "Measurement harness changed",
    )
    require(
        all(env[key] == manifest[key] for key in ("model", "revision")),
        "Different models in the two experiments",
    )
    require(manifest["serving"].endswith("@" + env["images"]["llm"]), "Different serving images")
    require(runs[0]["window_us"] >= 300_000_000, "Load window shorter than five minutes")
    for run in runs:
        require(
            run["sequence"] == list(CASES)
            and [r["case"] for r in run["warmup"]] == list(CASES[:3])
            and run["timeout_s"] == TIMEOUT
            and run["poll_ms"] == int(POLL * 1000),
            "Workload differs from the benchmark protocol",
        )
    require(draw(runs) == (folder / "load/latency.svg").read_text(encoding="utf-8"), "Changed plot")
    verify_contracts(read("contracts.json"))
    print("Model, gate, load and chart match the saved observations. Contract checks recorded.")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("folder", type=Path, nargs="?", default=Path("docs/results"))
    verify(cli.parse_args().folder)
