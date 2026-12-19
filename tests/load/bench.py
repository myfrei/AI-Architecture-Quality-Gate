"""Bounded, closed-loop benchmark against a dedicated local Quiz stack."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from http.client import HTTPException
from itertools import count
from pathlib import Path
from typing import Any
from uuid import uuid4

from examples.quiz.request import build
from infra.generation import PROFILES
from tests.api.check_api import Demo, check
from tests.load.prepare import index_counts
from tests.load.score import validate_attempts
from tests.observability.check_observability import Operator, attempt_timings, docker

CASES = ("P01", "P05", "P09", "P02", "P06", "P10")
POLL = 0.25
TIMEOUT = 120
ROOT = Path(__file__).resolve().parents[2]
Row = dict[str, Any]


def now() -> int:
    return time.monotonic_ns() // 1000


def request(demo: Demo, body: dict[str, str], case: str, origin: int, client: int, seq: int) -> Row:
    traces: list[str] = []
    key = uuid4().hex
    start = now()
    deadline = start + TIMEOUT * 1_000_000
    row: Row = dict(client=client, seq=seq, case=case, start_us=start - origin, polls=0)

    def remaining() -> float:
        seconds = (deadline - now()) / 1e6
        if seconds <= 0:
            raise TimeoutError
        return float(seconds)

    try:
        job = demo.call(
            "A", "reviews", 202, body=body, key=key, trace_ids=traces, timeout=remaining()
        )
        row["post_us"] = now() - start
        row["_job"] = job["review_id"]
        while True:
            row["polls"] += 1
            reply = demo.call("A", "reviews/" + job["review_id"], timeout=remaining())
            finish = now()
            if finish > deadline:
                raise TimeoutError
            if reply["status"] == "DONE":
                check(reply["review_id"] == job["review_id"], "Wrong ticket")
                check(reply["head_sha"] == body["head_sha"], "Wrong request")
                check(reply["explanation_mode"] in {"MODEL", "TEMPLATE"}, "Unknown mode")
                check(reply["verdict"] == "BLOCK", "Unexpected verdict")
                row.update(status="done", mode=reply["explanation_mode"])
                break
            if reply["status"] not in {"RUNNING", "QUEUED"}:
                row["status"] = "failed"
                break
            time.sleep(min(POLL, remaining()))
    except TimeoutError:
        finish = now()
        row["status"] = "timeout"
    except (OSError, HTTPException, AssertionError, KeyError, ValueError):
        finish = now()
        row["status"] = "error"
    row["end_us"] = finish - origin
    row["_trace"] = traces[0] if traces else None
    return row


def decode_memory(value: str) -> int:
    amount = value.partition("/")[0].strip()
    match = re.fullmatch(r"([0-9.]+)([KMGT]?)i?B", amount)
    if not match:
        raise ValueError("Unrecognised docker stats unit")
    scale = {"": 1, "K": 1024, "M": 1024**2, "G": 1024**3, "T": 1024**4}
    return round(float(match[1]) * scale[match[2]])


def memory(ids: dict[str, str], stop: threading.Event, origin: int) -> list[Row]:
    samples: list[Row] = []
    names = {value: key for key, value in ids.items()}
    while not stop.is_set():
        raw = docker("stats", "--no-stream", "--format", "{{.ID}} {{.MemUsage}}", *names)
        values = {
            names[uid]: decode_memory(text)
            for uid, text in (line.split(maxsplit=1) for line in raw.decode().splitlines())
        }
        if stop.is_set():
            break
        check(len(values) == len(names), "Missing memory sample")
        samples.append(
            dict(
                at_us=now() - origin,
                total_bytes=sum(values.values()),
                worker_bytes=values["review-worker"],
                llm_bytes=values["llm"],
            )
        )
        stop.wait(3)
    return samples


def counters(op: Operator) -> dict[str, float]:
    op.wait_for_scrape()
    values = {}
    for family in ("tokens", "seconds"):
        for timing in ("decode", "request"):
            values[f"{timing}_{family}"] = op.value(
                f'archguard_generation_{family}_total{{timing="{timing}"}}'
            )
    for name in ("accepted", "replayed"):
        values[name] = op.value(f'archguard_http_requests_total{{outcome="{name}"}}')
    values["done"] = op.value('archguard_reviews_total{outcome="done"}')
    values["export_failures"] = op.value("archguard_export_failures_total")
    return values


def spans(op: Operator, trace: str) -> Row:
    raw = op.get(f"/jaeger/api/v3/traces/{trace}?raw_traces=true")
    events = [
        s
        for batch in raw.get("result", {}).get("resourceSpans", [])
        for group in batch["scopeSpans"]
        for s in group["spans"]
        if s["traceId"] == trace
    ]
    attempts = attempt_timings(events)
    durations: dict[str, int] = {}
    for span in events:
        name = span["name"]
        if name in {"review", "queue", "execute", "generate"}:
            delta = int(span["endTimeUnixNano"]) - int(span["startTimeUnixNano"])
            durations[name] = durations.get(name, 0) + delta // 1000
    check({"review", "queue", "execute"} <= durations.keys(), "Incomplete Jaeger trace")
    check(all(value >= 0 for value in durations.values()), "Invalid duration")
    return {
        "attempts": attempts,
        **{f"{name}_us": value for name, value in durations.items()},
        "search_retries": sum(
            1
            for s in events
            if s["name"] == "verify"
            and any(
                a["key"] == "outcome" and a["value"].get("stringValue") == "retry"
                for a in s["attributes"]
            )
        ),
        "lease_retries": sum(s["name"] == "execute" for s in events) - 1,
    }


def manifest(op: Operator) -> Row:
    git = ["git", "-C", str(ROOT)]
    dirty = subprocess.check_output(
        [
            *git,
            "status",
            "--porcelain",
            "--",
            "backend",
            "infra",
            "examples",
            "frontend",
            ":(exclude)infra/evaluation/**",
        ]
    )
    check(not dirty, "Benchmark requires a clean runtime tree")
    ids = {
        key: docker("inspect", "-f", "{{.Image}}", op.ids[key]).decode().strip()
        for key in ("api", "review-worker", "llm")
    }
    profiles = [m for m in PROFILES.values() if m.image.endswith("@" + ids["llm"])]
    check(len(profiles) == 1, "Unknown serving image")
    model = profiles[0]
    model.verify()
    return dict(
        runtime_sha=subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip(),
        harness_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        images=ids,
        model=model.model,
        revision=model.revision,
        docker=json.loads(
            docker(
                "info",
                "--format",
                '{"arch":"{{.Architecture}}","cpus":{{.NCPU}},"bytes":{{.MemTotal}},"version":"{{.ServerVersion}}"}',
            )
        ),
        index=index_counts(op),
    )


def measure(
    op: Operator,
    clients: int,
    seconds: int,
    workload: dict[str, tuple[Demo, dict[str, str]]] | None = None,
) -> Row:
    targets = workload if workload is not None else {key: (op.demo, build(key)) for key in CASES}
    sequence = list(targets)
    check(len(sequence) >= 3, "Need three warm-up requests")
    warmup = []
    for i, case in enumerate(sequence[:3]):
        endpoint, body = targets[case]
        row = request(endpoint, body, case, now(), 0, i)
        check(row["status"] == "done", "Warm-up failed")
        warmup.append(
            {"case": case, "mode": row["mode"], "elapsed_us": row["end_us"] - row["start_us"]}
        )
    before = counters(op)
    seq = count()
    start = threading.Event()
    stop = threading.Event()
    origin = 0
    window = seconds * 1_000_000

    def client(number: int) -> list[Row]:
        start.wait()
        rows = []
        while now() - origin < window:
            i = next(seq)
            case = sequence[i % len(sequence)]
            endpoint, body = targets[case]
            sample = request(endpoint, body, case, origin, number, i)
            rows.append(sample)
            if sample["status"] != "done":
                # Never turn a failing service into a hot retry loop.
                time.sleep(1)
        return rows

    with ThreadPoolExecutor(max_workers=clients + 1) as pool:
        futures = [pool.submit(client, i + 1) for i in range(clients)]
        started_at = datetime.now(UTC).isoformat()
        origin = now()
        start.set()
        sampling = pool.submit(memory, op.ids, stop, origin)
        try:
            rows = sorted([r for f in futures for r in f.result()], key=lambda r: r["seq"])
        finally:
            stop.set()
        samples = sampling.result()
    # Give both asynchronous OTLP batching stages time to export the last guard.
    time.sleep(2)
    after = counters(op)
    delta = {key: round(after[key] - value, 9) for key, value in before.items()}
    seen = set()
    for row in rows:
        job = row.pop("_job", None)
        trace = row.pop("_trace")
        if job:
            check(job not in seen, "Duplicate review")
            seen.add(job)
        if row["status"] == "done":
            row.update(spans(op, trace))
            validate_attempts(row)
    check(all(value >= 0 for value in delta.values()), "Counter reset")
    check(
        delta["done"] == sum(r["status"] == "done" for r in rows),
        "Concurrent workload or incomplete scrape",
    )
    check(delta["accepted"] == len(seen) and delta["replayed"] == 0, "Invalid submissions")
    return dict(
        started_at_utc=started_at,
        window_us=window,
        clients=clients,
        poll_ms=int(POLL * 1000),
        timeout_s=TIMEOUT,
        sequence=sequence,
        warmup=warmup,
        counters=delta,
        memory=[m for m in samples if m["at_us"] <= window],
        reviews=rows,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--monitor-port", type=int, default=16686)
    parser.add_argument("--seconds", type=int, default=300)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    check(args.project != "archguard" and 10 <= args.seconds <= 900, "Use a bounded dedicated run")
    op = Operator(args.project, args.port, args.monitor_port)
    context = manifest(op)
    check(context["index"]["FULL"]["assertions"] == 10, "Unexpected index")
    args.output.mkdir(parents=True, exist_ok=True)
    for clients in (1, 2):
        print(f"Starting warm-up and {args.seconds}s with {clients} client(s)", flush=True)
        path = args.output / f"c{clients}.json"
        check(not path.exists(), "Use a fresh output directory")
        data = measure(op, clients, args.seconds)
        with path.open("x", encoding="utf-8") as file:
            json.dump({"environment": context, **data}, file, indent=2, allow_nan=False)
            file.write("\n")
        print(f"Observed {len(data['reviews'])} reviews", flush=True)


if __name__ == "__main__":
    main()
