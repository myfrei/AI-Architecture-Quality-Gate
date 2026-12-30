"""Recompute the CPU baseline and compare it with the same direct probe on vLLM."""

import argparse
import hashlib
import json
import math
import re
from dataclasses import asdict
from pathlib import Path
from typing import Any

from infra.generation import PROFILES
from tests.agent.serving import settings, summary
from tests.agent.test_explanation import _public, prepare

Row = dict[str, Any]
CPU = Path(__file__).resolve().parents[2] / "docs/results/serving/gguf.json"


def positive(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError("Expected a numeric observation")
    if not math.isfinite(value) or value <= 0:
        raise ValueError("Expected a positive finite observation")
    return value


def validate(report: Row, profile: str) -> None:
    if report["issues"] != []:
        raise ValueError(f"{profile}: check issues")
    validate_observations(report, profile)


def validate_observations(report: Row, profile: str) -> None:
    """Recompute recorded windows, including short requests saved before a long timeout."""
    config = PROFILES[profile]
    prompt = prepare(_public())
    if not prompt:
        raise ValueError("Missing P01 prompt")
    expected = {
        "profile": profile,
        "model": config.model,
        "model_revision": config.revision,
        "image": config.image,
        "warmup": 1,
        "prompt_sha256": hashlib.sha256(
            json.dumps(asdict(prompt), sort_keys=True).encode()
        ).hexdigest(),
        "probe_sha256": hashlib.sha256(
            Path(__file__).with_name("engine_probe.py").read_bytes()
        ).hexdigest(),
    }
    for key, value in expected.items():
        if report[key] != value:
            raise ValueError(f"{profile}: check {key}")
    if type(report["warmup"]) is not int:
        raise ValueError("Invalid warmup count")
    flags = report["settings"]
    if settings(profile, [v for pair in flags.items() for v in pair]) != flags:
        raise ValueError("Unexpected server settings")
    rows = report["windows"]
    rounds = report["rounds"]
    if (
        type(rounds) is not int
        or not 1 <= rounds <= 10
        or [w["clients"] for w in rows] != [1, 2] * rounds
    ):
        raise ValueError("Incomplete set of windows")
    windows = list(rows)
    if "full_context" in report:
        full = report["full_context"]
        if (
            profile != "vllm"
            or full["clients"] != 2
            or any(
                type(r["prompt_tokens"]) is not int
                or r["prompt_tokens"] != 3712
                or r["tokens"] != 384
                for r in full["requests"]
            )
        ):
            raise ValueError("Expected two full contexts with 3712 input and 384 output tokens")
        windows.append(full)
    for w in windows:
        requests = w["requests"]
        n = len(requests)
        if n != w["clients"] or type(w["clients"]) is not int:
            raise ValueError("Wrong number of clients")
        if any(type(r["tokens"]) is not int or not 1 <= r["tokens"] <= 384 for r in requests):
            raise ValueError("Unexpected completion length")
        if profile == "vllm":
            active, usage = w["max_observed_running"], w["max_observed_kv_fraction"]
            if (
                isinstance(active, bool)
                or active not in (None, 0, 1, 2)
                or (active is not None and active > n)
                or (usage is not None and (isinstance(usage, bool) or not 0 <= usage <= 1))
            ):
                raise ValueError("Unexpected vLLM metrics")
        tokens = sum(r["tokens"] for r in requests)
        decoded = tokens - n if profile == "vllm" else tokens
        elapsed = positive(w["elapsed_ms"])
        overlap = positive(w["overlap_ms"]) if n == 2 else 0
        latency = [positive(r["latency_ms"]) for r in requests]
        if (
            max(latency) > elapsed + 0.002
            or overlap > min(latency) + 0.002
            or abs(sum(latency) - overlap - elapsed) > 0.003
            or (n == 1 and w["overlap_ms"] is not None)
        ):
            raise ValueError("Inconsistent client intervals")
        if (
            type(w["measured_tokens"]) is not int
            or w["measured_tokens"] != decoded
            or round(decoded / positive(w["decode_seconds"]), 3) != positive(w["decode_tok_s"])
            or abs(positive(w["total_tok_s"]) * elapsed / 1000 - tokens)
            > (elapsed + w["total_tok_s"]) / 2_000_000 + 1e-6
        ):
            raise ValueError("Inconsistent token counts or timings")
    if summary(rows) != report["summary"]:
        raise ValueError("Summary disagrees with requests")


def gpu_notes(report: Row) -> list[str]:
    ram = report["gpu"]
    capacity = ram["total_mib"]
    samples = ram["samples_mib"]
    if (
        type(capacity) is not int
        or not isinstance(samples, list)
        or not samples
        or any(type(v) is not int or not 0 < v <= capacity for v in samples)
        or type(ram["peak_observed_mib"]) is not int
        or max(samples) != ram["peak_observed_mib"]
    ):
        raise ValueError("Inconsistent GPU memory samples")
    sizes = {
        int(m[1].replace(",", ""))
        for line in report["vllm_log"]
        if (m := re.fullmatch(r"GPU KV cache size: ([\d,]+) tokens", line, re.I))
    }
    if len(sizes) != 1 or min(sizes) <= 0:
        raise ValueError("Missing or inconsistent KV cache capacity")
    tokens = sizes.pop()
    windows = [w for w in report["windows"] if w["clients"] == 2]
    active = [w["max_observed_running"] for w in windows]
    usage = [
        w["max_observed_kv_fraction"] for w in windows if w["max_observed_kv_fraction"] is not None
    ]
    fraction = f"{max(usage):.1%}".replace(".", ",") if usage else "нет отсчётов"
    observed = len(active) - active.count(None)
    notes = [
        f"Режим обработки весов AWQ в vLLM — `{report['settings']['--quantization']}`.",
        f"Наблюдаемый максимум VRAM — {max(samples)} из {capacity} МиБ.",
        f"Вместимость KV-кэша по журналу — {tokens} токенов. Два полных контекста требуют 8192.",
        f"Максимальная наблюдаемая доля занятого кэша в парных окнах P01 — {fraction}.",
        f"Счётчик активных запросов получен в {observed} из {len(active)} парных окон. "
        f"В {active.count(2)} окнах одновременно выполнялись два запроса.",
    ]
    if "full_context" not in report:
        notes.append(
            "Короткий запрос P01 не проверяет заполнение обоих контекстов до 4096 токенов."
        )
    else:
        full = report["full_context"]
        running = full["max_observed_running"]
        cache = full["max_observed_kv_fraction"]
        fraction = f"{cache:.1%}".replace(".", ",") if cache is not None else "нет отсчётов"
        notes.append(
            f"Отдельная проверка двух контекстов по 4096 токенов заняла "
            f"{full['elapsed_ms'] / 1000:.2f} с".replace(".", ",")
            + f". Наблюдаемый максимум занятости KV-кэша — {fraction}."
        )
        notes.append(
            "Сервер зарегистрировал две одновременно активные последовательности. "
            "Это не подтверждает одновременное заполнение всех 8192 позиций."
            if running == 2
            else "Одновременная работа с двумя длинными последовательностями не подтверждена."
        )
    return notes


def comparison(cpu: Row, gpu: Row | None = None) -> str:
    validate(cpu, "gguf")
    rows = [
        "| Профиль | Клиенты | Запросы | p50, мс | Максимум, мс | Декодирование, ток/с | Окно, ток/с |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    if gpu is not None:
        validate(gpu, "vllm")
        if gpu["rounds"] != cpu["rounds"]:
            raise ValueError("Run both profiles with the same number of rounds")
    for report in [cpu, gpu]:
        if report is None:
            continue
        for s in report["summary"]:
            rows.append(
                f"| {report['profile']} | {s['clients']} | {s['requests']} | {s['p50_ms']:.1f} "
                f"| {s['max_ms']:.1f} | {s['median_decode_tok_s']:.2f} "
                f"| {s['median_total_tok_s']:.2f} |".replace(".", ",")
            )
    if gpu is not None:
        rows.extend(["", *("- " + note for note in gpu_notes(gpu))])
    return "\n".join(rows)


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("vllm", nargs="?", type=Path)
    cli.add_argument("--cpu", type=Path, default=CPU)
    args = cli.parse_args()
    try:
        cpu = json.loads(args.cpu.read_text())
        gpu = json.loads(args.vllm.read_text()) if args.vllm else None
        if args.vllm and not isinstance(gpu, dict):
            raise ValueError("Expected a vLLM report")
        print(comparison(cpu, gpu))
    except (ValueError, KeyError, TypeError, AttributeError, OSError, OverflowError) as error:
        cli.error(f"Cannot compare measurements: {error}")


if __name__ == "__main__":
    main()
