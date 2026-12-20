"""Reproduce the two-project workload and verify all four measurement windows."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any

from examples.quiz.request import build
from tests.api.check_api import Demo, check
from tests.load import bench
from tests.load.score import distribution, require, validate_attempts
from tests.observability.check_observability import Operator

Row = dict[str, Any]
MIXED = tuple(x for case in bench.CASES for x in (case, "O" + case[1:]))
# Only the four original windows lack per-attempt timings.
LEGACY_WINDOWS = {
    "quiz/c1": "b326d83d31a44027464858f871a8936d5d54120e3b3ae60241627760d2c94f32",
    "quiz/c2": "9c8e0b71e285ff400828b1db187bbfe6f6224daf2318a23248986863dbc4c085",
    "mixed/c1": "490d0cd259bc24c62e9acf5ecea49f3b83b13f2b0a046fc450991852a94f3eaa",
    "mixed/c2": "aa051db8b399a4ba87be0e4728dce54082e41d4fca4d76cb644286338864efd9",
}
# The second series includes per-attempt timings. Its two mixed windows embed
# the digest of the collector at fc7d7cd. Pin the entire files, including that digest.
RECORDED_MIXED = {
    "mixed/c1": "56cb0494363f556f7cb4ce3e032a3821ead8c965b76c65f839e3c5f750ae7c80",
    "mixed/c2": "0cebaa41200b38b891fcb2cf758c58ee198ff400811a5350739fb8e4dcd45a4f",
}


def mixed(stack: str, port: int, monitor: int, folder: Path, seconds: int) -> None:
    from infra.projects import request

    from archguard.projects.package import load

    check(stack != "archguard" and 10 <= seconds <= 900, "Use a bounded, dedicated deployment")
    op = Operator(stack, port, monitor)
    context = bench.manifest(op)
    context["mixed_sha256"] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    orders = Demo(stack, port, "orders")
    check(op.demo.call("A", "workspace")["scope"] == "FULL", "Expected Quiz FULL")
    check(orders.call("A", "workspace")["scope"] == "TEAM", "Expected Orders TEAM")
    project, _ = load(bench.ROOT / "examples/orders")
    patch = request(
        project,
        "apps/checkout/sql/change.sql",
        "UPDATE billing.invoice SET quantity = 2",
        "Проверить изменение",
    )
    workload = {
        case: (orders, patch) if case.startswith("O") else (op.demo, build(case)) for case in MIXED
    }
    folder.mkdir(parents=True, exist_ok=False)
    for clients in (1, 2):
        print(f"Mixed workload, {clients} client(s)", flush=True)
        data = bench.measure(op, clients, seconds, workload)
        with (folder / f"c{clients}.json").open("x", encoding="utf-8") as file:
            json.dump({"environment": context, **data}, file, indent=2, allow_nan=False)
            file.write("\n")


def project_summary(rows: list[Row], window: int) -> Row:
    require(rows, "No project observations")
    finished = [r for r in rows if r["status"] == "done"]
    inside = [r for r in finished if r["end_us"] <= window]
    fallbacks = sum(r["mode"] == "TEMPLATE" for r in inside)
    return dict(
        submitted=len(rows),
        completed=len(inside),
        drained=len(finished) - len(inside),
        errors=len(rows) - len(finished),
        timeouts=sum(r["status"] == "timeout" for r in rows),
        rps=round(len(inside) * 1e6 / window, 6),
        templates=fallbacks,
        span_anomalies=sum(r.get("generate_us", 0) > r["execute_us"] for r in finished),
        template_share=round(fallbacks / len(inside), 6) if inside else None,
        latency=distribution([r["end_us"] - r["start_us"] for r in inside]),
        queue=distribution([r["queue_us"] for r in inside]),
    )


def validate_window(run: Row, *, historical: bool = False) -> None:
    """Check queue and client measurements. Never derive latency from nested span times."""
    done = 0
    clients: dict[int, int] = {}
    sequence = run["sequence"]
    for i, r in enumerate(run["reviews"]):
        require(r["seq"] == i and r["case"] == sequence[i % len(sequence)], "Wrong case")
        c = r["client"]
        require(
            1 <= c <= run["clients"] and clients.get(c, 0) <= r["start_us"] < run["window_us"],
            "Overlapping or late start",
        )
        require(
            r["end_us"] >= r["start_us"] and r["status"] in {"done", "failed", "timeout", "error"},
            "Invalid result",
        )
        clients[c] = r["end_us"]
        if r["status"] == "done":
            done += 1
            require(r["mode"] in ("MODEL", "TEMPLATE"), "Unknown mode")
            for key in ("queue_us", "execute_us", "review_us", "post_us"):
                require(type(r[key]) is int and r[key] >= 0, "Missing duration")
            if r["mode"] == "MODEL":
                require(r.get("generate_us", 0) > 0, "Missing generation span")
            if not historical:
                validate_attempts(r)
    counters = run["counters"]
    require(
        len(clients) == run["clients"]
        and counters["done"] == done
        and done <= counters["accepted"] <= len(run["reviews"])
        and counters["replayed"] == 0
        and counters["export_failures"] == 0,
        "Counter mismatch",
    )


def calculate(folder: Path) -> Row:
    results: Row = {}
    baseline = None
    for name, sequence in (("quiz", bench.CASES), ("mixed", MIXED)):
        for n in (1, 2):
            raw = (folder / name / f"c{n}.json").read_bytes()
            key = f"{name}/c{n}"
            digest = hashlib.sha256(raw).hexdigest()
            historical = digest == LEGACY_WINDOWS[key]
            run = json.loads(raw)
            context = dict(run["environment"])
            if name == "mixed":
                mixed_digest = context.pop("mixed_sha256")
                require(
                    historical
                    or digest == RECORDED_MIXED[key]
                    or mixed_digest == hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                    "Changed mixed workload",
                )
            if baseline is None:
                baseline = context
            require(
                context == baseline
                and (
                    historical
                    or context["harness_sha256"]
                    == hashlib.sha256(Path(bench.__file__).read_bytes()).hexdigest()
                ),
                "Different runtime or measurement code",
            )
            require(
                run["window_us"] == 300_000_000
                and run["clients"] == n
                and run["poll_ms"] == 250
                and run["timeout_s"] == 120,
                "Invalid protocol",
            )
            require(
                run["sequence"] == list(sequence)
                and [r["case"] for r in run["warmup"]] == list(sequence[:3]),
                "Unexpected workload",
            )
            validate_window(run, historical=historical)
            by_project = {}
            for project, prefix in (("quiz", "P"), ("orders", "O")):
                if project == "orders" and name != "mixed":
                    continue
                rows = [r for r in run["reviews"] if r["case"].startswith(prefix)]
                by_project[project] = project_summary(rows, run["window_us"])
            results[key] = {
                "rps": round(
                    sum(p["completed"] for p in by_project.values()) * 1e6 / run["window_us"], 6
                ),
                "projects": by_project,
            }
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    job = commands.add_parser("mixed")
    job.add_argument("--project", required=True)
    job.add_argument("--port", type=int, required=True)
    job.add_argument("--monitor-port", type=int, default=16686)
    job.add_argument("--seconds", type=int, default=300)
    job.add_argument("--output", type=Path, required=True)
    commands.add_parser("score").add_argument("folder", type=Path)
    args = parser.parse_args()
    if args.action == "mixed":
        mixed(args.project, args.port, args.monitor_port, args.output, args.seconds)
    else:
        print(json.dumps(calculate(args.folder), indent=2))


if __name__ == "__main__":
    main()
