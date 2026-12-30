"""Plot measured client latency and queue time without third-party dependencies."""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from typing import Any

from .score import calculate


def review_count(count: int) -> str:
    if 11 <= count % 100 <= 14:
        return f"{count} проверок"
    if count % 10 == 1:
        return f"{count} проверка"
    if count % 10 in (2, 3, 4):
        return f"{count} проверки"
    return f"{count} проверок"


def draw(runs: list[dict[str, Any]]) -> str:
    end = runs[0]["window_us"]
    done = [
        [r for r in run["reviews"] if r["status"] == "done" and r["end_us"] <= end] for run in runs
    ]
    limit = max(
        2,
        math.ceil(
            max((r["end_us"] - r["start_us"] for rows in done for r in rows), default=0) / 2e6
        )
        * 2,
    )
    result = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="1000" height="486" viewBox="0 0 1000 486" role="img" aria-labelledby="title description">',
        '<title id="title">Время проверки и ожидания в очереди</title>',
        '<desc id="description">Каждая пара точек соответствует одному завершённому запросу. '
        "По горизонтали показан момент отправки в секундах от начала окна.</desc>",
        '<rect width="1000" height="486" fill="#ffffff"/>',
        '<g font-family="system-ui, sans-serif" fill="#16293a">',
        '<text x="32" y="37" font-size="21" font-weight="650">Длительность проверки, с</text>',
        '<circle cx="570" cy="31" r="5" fill="#006f74"/><text x="584" y="36" font-size="15">От POST до DONE</text>',
        '<path d="M804 26l5 5-5 5-5-5z" fill="#b14e20"/><text x="818" y="36" font-size="15">Из них в очереди</text>',
    ]
    for n, rows in enumerate(done):
        top = 85 + 194 * n
        title = "Один клиент" if n == 0 else "Два клиента"
        result.append(
            f'<text x="32" y="{top - 16}" font-size="16" font-weight="600">{title} · {review_count(len(rows))}</text>'
        )
        for tick in range(5):
            y = top + tick * 32
            result.append(f'<path d="M78 {y}h878" stroke="#dbe4ea"/>')
            label = f"{limit * (4 - tick) / 4:g}".replace(".", ",")
            result.append(
                f'<text x="64" y="{y + 5}" font-size="13" text-anchor="end">{label}</text>'
            )
        for tick in range(6):
            x = 78 + tick * 878 / 5
            result.append(
                f'<text x="{x:g}" y="{top + 151}" font-size="13" text-anchor="middle">{end / 1e6 * tick / 5:g}</text>'
            )
        for r in rows:
            x = 78 + 878 * r["start_us"] / end
            elapsed = top + 128 - 128 * (r["end_us"] - r["start_us"]) / 1e6 / limit
            wait = top + 128 - 128 * r["queue_us"] / 1e6 / limit
            result.append(f'<circle cx="{x:.2f}" cy="{elapsed:.2f}" r="2.9" fill="#006f74"/>')
            result.append(
                f'<path d="M{x:.2f} {wait - 3.5:.2f}l3.5 3.5-3.5 3.5-3.5-3.5z" fill="#b14e20"/>'
            )
    result.append(
        '<text x="517" y="468" text-anchor="middle" font-size="15">Время отправки от начала окна, с</text></g></svg>'
    )
    return "\n".join(result) + "\n"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    folder = parser.parse_args().folder
    calculate(folder)
    data = [json.loads((folder / f"c{n}.json").read_text(encoding="utf-8")) for n in (1, 2)]
    (folder / "latency.svg").write_text(draw(data), encoding="utf-8")
