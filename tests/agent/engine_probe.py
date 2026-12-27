"""Executed inside the private inference network with one fixed, synthetic prompt."""

import json
import math
import sys
import time
from concurrent.futures import ThreadPoolExecutor, wait
from http.client import HTTPConnection
from threading import Barrier
from typing import Any

Row = dict[str, Any]
DECODE = "vllm:request_decode_time_seconds"
TOKENS = "vllm:request_generation_tokens"
RUNNING = "vllm:num_requests_running"
CACHE = "vllm:kv_cache_usage_perc"


def request(path: str, data: bytes | None = None) -> bytes:
    conn = HTTPConnection("llm", 8080, timeout=90)
    try:
        conn.request(
            "GET" if data is None else "POST", path, data, {"Content-Type": "application/json"}
        )
        response = conn.getresponse()
        raw = response.read(2**20 + 1)
        if response.status != 200 or len(raw) > 2**20:
            raise RuntimeError(f"Local inference service returned {response.status}")
        return raw
    finally:
        conn.close()


def counters(raw: bytes) -> dict[str, float]:
    result: dict[str, float] = {}
    for line in raw.decode().splitlines():
        name = line.partition("{")[0].partition(" ")[0]
        if name in {DECODE + "_sum", DECODE + "_count", TOKENS + "_sum", RUNNING, CACHE}:
            value = float(line.rsplit(None, 1)[1])
            if not math.isfinite(value) or value < 0:
                raise ValueError("Invalid decode metric")
            result[name] = result.get(name, 0) + value
    return result


def decode_rate(
    before: dict[str, float], after: dict[str, float], clients: int, tokens: int
) -> float | None:
    # Exclude first tokens (prefill) and reject windows with unrelated traffic.
    def delta(key: str) -> float:
        return after.get(key, 0) - before.get(key, 0)

    seconds = delta(DECODE + "_sum")
    if (
        delta(DECODE + "_count") == clients
        and delta(TOKENS + "_sum") == tokens
        and tokens > clients
        and seconds > 0
    ):
        return (tokens - clients) / seconds
    return None


def window(data: bytes, gpu: bool, clients: int) -> Row:
    barrier = Barrier(clients, timeout=5)

    def send() -> Row:
        barrier.wait()
        started = time.monotonic()
        result = json.loads(request("/v1/chat/completions", data))
        finished = time.monotonic()
        if result["choices"][0]["finish_reason"] != "stop":
            raise ValueError("Incomplete generation")
        tokens = result["usage"]["completion_tokens"]
        if not isinstance(tokens, int) or not 1 <= tokens <= 384:
            raise ValueError("Invalid output length")
        row = dict(start=started, end=finished, tokens=tokens)
        if not gpu:
            timing = result["timings"]
            if timing["predicted_n"] != tokens or not 0 < timing["predicted_ms"] < 90000:
                raise ValueError("Missing or inconsistent decode timing")
            row["decode_ms"] = timing["predicted_ms"]
        return row

    before = counters(request("/metrics")) if gpu else {}
    samples = []
    with ThreadPoolExecutor(clients) as pool:
        futures = [pool.submit(send) for _ in range(clients)]
        while gpu and wait(futures, timeout=0.15).not_done:
            samples.append(counters(request("/metrics")))
        rows = [f.result() for f in futures]
    tokens = sum(r["tokens"] for r in rows)
    if gpu:
        after = counters(request("/metrics"))
        rate = decode_rate(before, after, clients, tokens)
        for _ in range(10):
            if rate is not None:
                break
            time.sleep(0.1)
            after = counters(request("/metrics"))
            rate = decode_rate(before, after, clients, tokens)
        seconds = after.get(DECODE + "_sum", 0) - before.get(DECODE + "_sum", 0)
        evidence = dict(
            decode_seconds=seconds if rate else None,
            measured_tokens=tokens - clients if rate else None,
            max_observed_running=max((s[RUNNING] for s in samples if RUNNING in s), default=None),
            max_observed_kv_fraction=max((s[CACHE] for s in samples if CACHE in s), default=None),
        )
    else:
        seconds = sum(r["decode_ms"] for r in rows) / 1000
        rate = tokens / seconds
        evidence = dict(decode_seconds=seconds, measured_tokens=tokens)
    overlap = min(r["end"] for r in rows) - max(r["start"] for r in rows)
    elapsed = max(r["end"] for r in rows) - min(r["start"] for r in rows)
    return dict(
        clients=clients,
        requests=[
            {"tokens": r["tokens"], "latency_ms": round(1000 * (r["end"] - r["start"]), 3)}
            for r in rows
        ],
        overlap_ms=round(max(0, overlap) * 1000, 3) if clients > 1 else None,
        elapsed_ms=round(1000 * elapsed, 3),
        total_tok_s=round(tokens / elapsed, 3),
        decode_tok_s=round(rate, 3) if rate else None,
        **evidence,
    )


if __name__ == "__main__":
    from archguard.agent.explanation import Prompt
    from archguard.agent.generation import payload

    config = json.load(sys.stdin)
    data = json.dumps(payload(Prompt(**config["prompt"])), allow_nan=False).encode()
    window(data, config["gpu"], 1)
    runs = [window(data, config["gpu"], n) for _ in range(config["rounds"]) for n in (1, 2)]
    print(json.dumps(runs, allow_nan=False))
