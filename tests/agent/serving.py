"""Compare one and two direct clients on a dedicated, already running local profile."""

import argparse
import hashlib
import json
import re
import statistics
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from threading import Event
from typing import Any

from infra.generation import AWQ_KERNELS, PROFILES
from tests.agent.test_explanation import _public, prepare
from tests.api.check_lifecycle import container

Row = dict[str, Any]


def settings(profile: str, cmd: list[str]) -> dict[str, str]:
    expected = (
        {
            "--max-model-len": "4096",
            "--max-num-seqs": "2",
            "--gpu-memory-utilization": "0.85",
            "--quantization": AWQ_KERNELS,
            "--dtype": "half",
        }
        if profile == "vllm"
        else {"--parallel": "1", "--threads": "4", "--ctx-size": "4096"}
    )
    observed = {}
    for flag, allowed in expected.items():
        if cmd.count(flag) != 1 or cmd.index(flag) + 1 == len(cmd):
            raise ValueError(f"Unexpected serving parameter {flag}")
        value = cmd[cmd.index(flag) + 1]
        if value not in (allowed if isinstance(allowed, tuple) else (allowed,)):
            raise ValueError(f"Unexpected serving parameter {flag}")
        observed[flag] = value
    return observed


def excerpts(log: str) -> list[str]:
    # Only export matched numeric fragments. Container logs may contain unrelated data.
    pattern = (
        r"GPU KV cache size: [\d,]+ tokens|"
        r"Maximum concurrency for [\d,]+ tokens per request: [\d.]+x|"
        r"Avg generation throughput: [\d.]+ tokens/s"
    )
    return list(dict.fromkeys(re.findall(pattern, log, re.I)))


def sample(device: str, stop: Event) -> Row:
    values: list[int] = []
    card = ""
    total = 0
    while not stop.is_set():
        raw = subprocess.check_output(
            [
                "docker",
                "exec",
                device,
                "nvidia-smi",
                "--query-gpu=name,memory.used,memory.total",
                "--format=csv,noheader,nounits",
            ],
            text=True,
            timeout=10,
        )
        name, used, capacity = (s.strip() for s in raw.split(","))
        if (card and (card != name or total != int(capacity))) or not 0 < int(used) <= int(
            capacity
        ):
            raise ValueError("Inconsistent GPU sample")
        card, total = name, int(capacity)
        values.append(int(used))
        stop.wait(0.25)
    if not values:
        raise RuntimeError("No GPU memory samples")
    return {
        "device": card,
        "total_mib": total,
        "peak_observed_mib": max(values),
        "samples_mib": values,
    }


def summary(rows: list[Row]) -> list[Row]:
    result = []
    for clients in (1, 2):
        group = [r for r in rows if r["clients"] == clients]
        times = [req["latency_ms"] for r in group for req in r["requests"]]
        decode = [r["decode_tok_s"] for r in group]
        result.append(
            dict(
                clients=clients,
                requests=len(times),
                p50_ms=round(statistics.median(times), 3),
                max_ms=max(times),
                median_total_tok_s=statistics.median(r["total_tok_s"] for r in group),
                median_decode_tok_s=statistics.median(decode) if all(decode) else None,
            )
        )
    return result


def measure(stack: str, profile: str, rounds: int, *, full_context: bool = False) -> Row:
    if full_context and profile != "vllm":
        raise ValueError("Full contexts require the vLLM profile")
    server = container(stack, "llm")
    worker = container(stack, "review-worker")
    cfg = PROFILES[profile]
    image, cmd, started, status = json.loads(
        subprocess.check_output(
            [
                "docker",
                "inspect",
                "--format",
                "[{{json .Config.Image}},{{json .Config.Cmd}},{{json .State.StartedAt}},{{json .State.Health.Status}}]",
                server,
            ],
            timeout=10,
        )
    )
    if status != "healthy" or image != cfg.image:
        raise ValueError("Run stack.py check for the requested profile first")
    flags = settings(profile, cmd)
    if full_context and "--no-enable-prefix-caching" not in cmd:
        raise ValueError("Disable prefix caching for the two full contexts")
    prompt = prepare(_public())
    if not prompt:
        raise ValueError("Missing P01 prompt")
    body = asdict(prompt)
    signature = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
    gpu = profile == "vllm"
    extra: Row = {
        "probe_sha256": hashlib.sha256(
            Path(__file__).with_name("engine_probe.py").read_bytes()
        ).hexdigest()
    }
    code = Path(__file__).with_name("engine_probe.py").read_text()
    stop = Event()
    started_at = datetime.now(UTC).isoformat()
    with ThreadPoolExecutor(1) as pool:
        memory = pool.submit(sample, server, stop) if gpu else None
        try:
            measured = json.loads(
                subprocess.check_output(
                    ["docker", "exec", "-i", worker, "python", "-c", code],
                    input=json.dumps(
                        dict(prompt=body, rounds=rounds, gpu=gpu, full_context=full_context)
                    ),
                    text=True,
                    timeout=120 * (rounds * 2 + 1 + int(full_context)),
                )
            )
        finally:
            stop.set()
        if memory:
            extra["gpu"] = memory.result()
    if gpu:
        logs = subprocess.check_output(
            ["docker", "logs", "--since", started, server], stderr=subprocess.STDOUT, timeout=30
        )
        extra["vllm_log"] = excerpts(logs.decode(errors="replace"))
    if (
        subprocess.check_output(
            ["docker", "inspect", "--format", "{{.State.StartedAt}}", server], text=True, timeout=10
        ).strip()
        != started
    ):
        raise RuntimeError("Server restarted during measurement")
    rows = measured["windows"]
    issues = []
    if full_context:
        context = measured.get("full_context")
        if context is None:
            issues.append("Long requests failed: " + measured["context_error"])
        else:
            extra["full_context"] = context
            if not context["overlap_ms"] or not context["decode_tok_s"]:
                issues.append("Incomplete two-client long-context window")
    if any(r["clients"] == 2 and not r["overlap_ms"] for r in rows):
        issues.append("Clients did not overlap")
    if any(not r["decode_tok_s"] for r in rows):
        issues.append("Decode counters missing or inconsistent with the measured requests")
    if gpu and not any("kv cache size" in line.lower() for line in extra["vllm_log"]):
        issues.append("No KV size in current startup log")
    return {
        "started_utc": started_at,
        "profile": profile,
        "model": cfg.model,
        "model_revision": cfg.revision,
        "image": image,
        "settings": flags,
        "prompt_sha256": signature,
        "warmup": 1,
        "rounds": rounds,
        "summary": summary(rows),
        "windows": rows,
        **extra,
        "issues": issues,
    }


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--stack", required=True)
    cli.add_argument("--profile", choices=list(PROFILES), required=True)
    cli.add_argument("--rounds", type=int, choices=range(1, 11), default=3)
    cli.add_argument("--out", type=Path, required=True)
    cli.add_argument(
        "--full-context", action="store_true", help="Also test 2 × (3712 + 384) tokens on vLLM"
    )
    args = cli.parse_args()
    if args.out.exists():
        cli.error("Choose a new output file")
    if args.full_context and args.profile != "vllm":
        cli.error("--full-context requires --profile vllm")
    report = measure(args.stack, args.profile, args.rounds, full_context=args.full_context)
    with args.out.open("x", encoding="utf-8") as file:
        json.dump(report, file, indent=2, ensure_ascii=False, allow_nan=False)
        file.write("\n")
    print(json.dumps(report["summary"], indent=2))
    if report["issues"]:
        cli.error("Incomplete measurement: " + ", ".join(report["issues"]))


if __name__ == "__main__":
    main()
