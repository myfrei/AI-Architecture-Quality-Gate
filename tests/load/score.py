"""Recalculate the load report from anonymous observations, using only the standard library."""

from __future__ import annotations

import argparse
import json
import math
from collections import Counter
from pathlib import Path
from statistics import median
from typing import Any

Row = dict[str, Any]


def require(condition: object, message: str) -> None:
    if not condition:
        raise ValueError(message)


def validate_attempts(row: Row) -> None:
    """Recheck generation boundaries at ns precision, before summing retries."""
    attempts = row.get("attempts")
    if not isinstance(attempts, list) or len(attempts) not in (1, 2):
        raise ValueError("Missing attempts")
    require(row["lease_retries"] == len(attempts) - 1, "Lease count mismatch")
    execute = generate = 0
    for number, timing in enumerate(attempts, 1):
        require(
            isinstance(timing, dict)
            and all(type(value) is int for value in timing.values())
            and timing.get("attempt") == number
            and timing.get("execute_ns", -1) >= 0,
            "Invalid attempt",
        )
        duration = timing["execute_ns"]
        execute += duration // 1000
        if "generate_start_ns" in timing or "generate_end_ns" in timing:
            start, end = timing.get("generate_start_ns", -1), timing.get("generate_end_ns", -1)
            require(0 <= start <= end <= duration, "Generation outside its execution")
            generate += (end - start) // 1000
        elif row["mode"] == "MODEL" and number == len(attempts):
            raise ValueError("Missing generation in final attempt")
    require(
        execute == row["execute_us"] and generate == row.get("generate_us", 0),
        "Span totals mismatch",
    )


def nearest(values: list[int], percentile: int) -> float | None:
    """Nearest rank, returned in milliseconds. There is no quantile of an empty sample."""
    if not 1 <= percentile <= 100:
        raise ValueError("Invalid percentile")
    if not values:
        return None
    return sorted(values)[math.ceil(percentile * len(values) / 100) - 1] / 1000


def distribution(values: list[int]) -> Row:
    return {"n": len(values), "p50_ms": nearest(values, 50), "p95_ms": nearest(values, 95)}


def speed(counters: Row, timing: str) -> Row:
    tokens = counters[timing + "_tokens"]
    seconds = counters[timing + "_seconds"]
    require(
        math.isfinite(seconds)
        and math.isfinite(tokens)
        and seconds >= 0
        and tokens >= 0
        and int(tokens) == tokens,
        "Invalid generation counters",
    )
    require(bool(tokens) == bool(seconds), "Incomplete generation timing")
    return {
        "tokens": int(tokens),
        "seconds": seconds,
        "tokens_per_second": round(tokens / seconds, 3) if seconds else None,
    }


def summarize(data: Row) -> Row:
    window = data["window_us"]
    clients = data["clients"]
    rows = data["reviews"]
    counters = data["counters"]
    sequence = data["sequence"]
    require(window > 0 and clients in (1, 2) and rows and sequence, "Invalid workload")
    require(len(data["warmup"]) == 3, "Incomplete warm-up")
    starts: dict[int, int] = {}
    for seq, row in enumerate(rows):
        client = row["client"]
        require(
            row["seq"] == seq and row["case"] == sequence[seq % len(sequence)],
            "Workload order differs",
        )
        require(
            1 <= client <= clients and starts.get(client, 0) <= row["start_us"] < window,
            "Overlapping or out-of-window submissions",
        )
        require(row["end_us"] >= row["start_us"], "Negative latency")
        starts[client] = row["end_us"]
        require(row["status"] in {"done", "failed", "error", "timeout"}, "Unknown outcome")
        if row["status"] == "done":
            require(row["mode"] in ("MODEL", "TEMPLATE"), "Missing explanation mode")
            for key in (
                "post_us",
                "review_us",
                "queue_us",
                "execute_us",
                "lease_retries",
                "search_retries",
            ):
                require(type(row[key]) is int and row[key] >= 0, "Invalid observation: " + key)
            require(row["mode"] != "MODEL" or row.get("generate_us", 0) > 0, "Missing model span")
            require(
                0 <= row.get("generate_us", 0) <= row["execute_us"], "Invalid generation duration"
            )
            if "attempts" in row:
                validate_attempts(row)
    require(len(starts) == clients, "Missing client")
    completed = [r for r in rows if r["status"] == "done"]
    require(
        counters["done"] == len(completed) and counters["replayed"] == 0,
        "Worker counters do not match",
    )
    require(len(completed) <= counters["accepted"] <= len(rows), "Invalid admission count")
    inside = [r for r in completed if r["end_us"] <= window]
    outcomes = Counter(r["status"] for r in rows)
    per_mode = {}
    for mode in ("MODEL", "TEMPLATE"):
        subset = [r for r in inside if r["mode"] == mode]
        per_mode[mode] = {
            "done": len(subset),
            "rps": round(len(subset) * 1e6 / window, 6),
            "latency": distribution([r["end_us"] - r["start_us"] for r in subset]),
        }
    times = {
        key: distribution([r[key] for r in inside if key in r])
        for key in ("post_us", "review_us", "queue_us", "execute_us", "generate_us")
    }
    times["client"] = distribution([r["end_us"] - r["start_us"] for r in inside])
    queue_halves = [
        [r["queue_us"] for r in inside if (r["start_us"] < window / 2) == first]
        for first in (True, False)
    ]
    samples = data["memory"]
    require(
        all(
            0 <= m["at_us"] <= window and 0 < m["worker_bytes"] + m["llm_bytes"] <= m["total_bytes"]
            for m in samples
        ),
        "Invalid memory sample",
    )
    return {
        "clients": clients,
        "window_seconds": window / 1e6,
        "started": len(rows),
        "accepted": int(counters["accepted"]),
        "done": len(inside),
        "late_done": len(completed) - len(inside),
        "drain_ms": max(0, max(starts.values()) - window) / 1000,
        "errors": outcomes["failed"] + outcomes["error"],
        "timeouts": outcomes["timeout"],
        "rps": round(len(inside) * 1e6 / window, 6),
        "done_by_case": dict(sorted(Counter(r["case"] for r in inside).items())),
        "modes": per_mode,
        "durations": times,
        "median_queue_ms_by_half": [
            median(items) / 1000 if items else None for items in queue_halves
        ],
        "lease_retries": sum(r["lease_retries"] for r in inside),
        "search_retries": sum(r["search_retries"] for r in inside),
        "all_submissions": {
            "polls": sum(r["polls"] for r in rows),
            "replayed": int(counters["replayed"]),
            "export_failures": int(counters["export_failures"]),
            "decode": speed(counters, "decode"),
            "request": speed(counters, "request"),
        },
        "memory_samples": len(samples),
        "sampled_peak_mib": {
            key: round(max(m[key + "_bytes"] for m in samples) / 2**20, 2) if samples else None
            for key in ("total", "worker", "llm")
        },
    }


def calculate(folder: Path) -> Row:
    def read(name: str) -> Row:
        return dict(json.loads((folder / name).read_text(encoding="utf-8")))

    ingest = read("import.json")
    first = read("c1.json")
    second = read("c2.json")
    require((first["clients"], second["clients"]) == (1, 2), "Expected one and two clients")
    for field in ("environment", "sequence", "poll_ms", "timeout_s", "window_us"):
        require(first[field] == second[field], "Profiles differ: " + field)
    require(ingest["index"] == first["environment"]["index"], "Unexpected index size")
    require(
        ingest["elapsed_us"] >= sum(ingest["uploads_with_checks_us"]) + ingest["publication_us"],
        "Invalid import duration",
    )
    return {
        "import_seconds": ingest["elapsed_us"] / 1e6,
        "runs": [summarize(first), summarize(second)],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--check", action="store_true", help="Compare with summary.json")
    args = parser.parse_args()
    result = calculate(args.folder)
    if args.check:
        expected = json.loads((args.folder / "summary.json").read_text(encoding="utf-8"))
        require(result == expected, "Stored metrics differ")
        print("Load metrics: OK")
    else:
        print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
