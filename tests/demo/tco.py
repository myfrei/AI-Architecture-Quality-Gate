"""Recalculate the ArchGuard cost comparison offline, in RUB at constant prices."""

import argparse
import json
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

from tests.explanations import score

ROOT = Path(__file__).resolve().parents[2] / "docs" / "economics"
MONTHS = 36
HOURS = 730  # Average month of a 365-day year
Inputs = dict[str, Decimal]
Results = dict[str, Decimal | None]


def read(path: Path) -> dict[str, Any]:
    """Accept finite nonnegative costs, hours and quantities. Rates are fractions."""

    def value(key: str, item: Any) -> None:
        if isinstance(item, dict):
            for name, field in item.items():
                value(name, field)
            return
        if not isinstance(item, Decimal) or not item.is_finite() or item < 0:
            raise ValueError(f"Invalid input: {key}")
        if key in {"coverage", "reuse", "reserve"} and item > 1:
            raise ValueError(f"Fraction outside [0, 1]: {key}")
        if key in {"changes_month", "vcpus", "gpu_nodes"} and item % 1:
            raise ValueError(f"Expected integer: {key}")

    data: dict[str, Any] = json.loads(
        path.read_text(encoding="utf-8"), parse_float=Decimal, parse_int=Decimal
    )
    value("inputs", data)
    return data


def gpu_hour(prices: Inputs) -> Decimal:
    """A standard-v3-t4 node includes its own CPU and RAM."""
    return prices["gpu"] + 8 * prices["gpu_cpu"] + 32 * prices["gpu_ram"]


def demo(prices: Inputs, config: Inputs, window: Inputs) -> Inputs:
    if window["vm_hours"] > window["disk_hours"]:
        raise ValueError("The boot disk must exist for the entire VM run")
    compute = window["vm_hours"] * (gpu_hour(prices) + prices["ipv4"])
    storage = window["disk_hours"] * config["ssd_gib"] * prices["ssd"]
    total = compute + storage + config["paid_egress_gib"] * prices["egress"]
    return {
        "compute": compute,
        "storage": storage,
        "total": total,
        "budget": total * (1 + config["reserve"]),
    }


def economics(prices: Inputs, work: Inputs, site: Inputs) -> Results:
    compute = HOURS * (
        site["vcpus"] * prices["cpu"]
        + site["ram_gib"] * prices["ram"]
        + site["gpu_nodes"] * gpu_hour(prices)
    )
    disks = HOURS * (site["ssd_gib"] * prices["ssd"] + site["snapshot_gib"] * prices["snapshot"])
    engineer, architect = work["engineer_rate"], work["architect_rate"]
    setup = engineer * site["setup_engineer"] + architect * site["setup_architect"]
    support = engineer * site["ops_engineer"] + architect * site["ops_architect"]
    monthly = compute + disks + support + site["shared_month"]
    total = setup + MONTHS * monthly
    count = work["changes_month"] * work["coverage"]
    minutes = work["manual_minutes"] - work["assisted_minutes"]
    # Extra manual effort is charged in full. Only reusable savings earn credit.
    per_minute = architect * work["reuse"] / 60
    benefit = minutes * (per_minute if minutes >= 0 else architect / 60)
    net = MONTHS * benefit * count - total
    return {
        "setup": setup,
        "compute": compute,
        "disks": disks,
        "shared": site["shared_month"],
        "support": support,
        "monthly": monthly,
        "quarter": setup + monthly * 3,
        "year1": setup + monthly * 12,
        "tco": total,
        "unit": total / (MONTHS * count) if count else None,
        "benefit_month": benefit * count,
        "net": net,
        "roi": net * 100 / total if total else None,
        "min_minutes": total / (MONTHS * count * per_minute) if count * per_minute else None,
        "min_changes": (total / (MONTHS * benefit)).to_integral_value(rounding=ROUND_CEILING)
        if benefit > 0
        else None,
    }


def fmt(number: Decimal | None, places: int = 2) -> str:
    if number is None:
        return "—"
    rounded = number.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)
    return f"{rounded:,.{places}f}".replace(",", " ").replace(".", ",")


def wait_seconds(summary: dict[str, Any]) -> Decimal:
    """Average paired change across the whole observed workload, including skips."""
    delta = summary["attempted_delta_us"] + summary["skipped_delta_us"]
    count = int(summary["all_pairs"]["delta"]["n"])
    return Decimal(delta) / (1_000_000 * count)


def comparison(data: dict[str, Any], summary: dict[str, Any]) -> str:
    """Keep the CPU allocation fixed and vary only time blocked by the extra wait."""
    seconds = wait_seconds(summary)
    work = data["work"]
    lines = [
        "| Режим CPU | Дополнительное ожидание, мин/мес. | Польза, ₽/мес. | Эффект за 36 мес., ₽ | ROI, % |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    for label, delay in (
        ("Шаблон", Decimal(0)),
        ("Qwen, параллельная работа", Decimal(0)),
        ("Qwen, полное ожидание", seconds / 60),
    ):
        adjusted = dict(work, assisted_minutes=work["assisted_minutes"] + delay)
        amounts = economics(data["prices"], adjusted, data["sites"]["cpu"])
        waiting = work["changes_month"] * work["coverage"] * delay
        row = [label, fmt(waiting), *(fmt(amounts[k]) for k in ("benefit_month", "net", "roi"))]
        lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines)


def report(data: dict[str, Any]) -> str:
    prices, work, sites, plan = (data[k] for k in ("prices", "work", "sites", "demo"))
    profiles = [economics(prices, work, sites[key]) for key in ("cpu", "t4", "target")]
    lines = [
        "| Показатель | Пилот CPU | Пилот T4 | Закрытый контур |",
        "| --- | ---: | ---: | ---: |",
    ]
    for key, label in (
        ("setup", "Внедрение, ₽"),
        ("compute", "Вычисления, ₽/мес."),
        ("disks", "SSD и копии, ₽/мес."),
        ("shared", "Общие сервисы, ₽/мес."),
        ("support", "Сопровождение, ₽/мес."),
        ("monthly", "Всего в месяц, ₽"),
        ("quarter", "Первые три месяца с внедрением, ₽"),
        ("year1", "Первый год с внедрением, ₽"),
        ("tco", "**TCO за 36 месяцев, ₽**"),
        ("unit", "На одно изменение, ₽"),
        ("benefit_month", "Польза от перераспределения времени, ₽/мес."),
        ("net", "Эффект за 36 месяцев за вычетом TCO, ₽"),
        ("roi", "ROI за 36 месяцев, %"),
        ("min_minutes", "Порог экономии на изменение, мин"),
        ("min_changes", "Порог применимых изменений в месяц, шт."),
    ):
        values = [fmt(p[key], 0 if key == "min_changes" else 2) for p in profiles]
        lines.append("| " + " | ".join([label, *values]) + " |")

    lines.extend(
        [
            "",
            "### Отдельная смета демонстрации",
            "",
            "| Вариант | ВМ, ч | Диск, ч | ВМ с IPv4, ₽ | SSD, ₽ | Всего с трафиком, ₽ | С резервом, ₽ |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for key, title in (
        ("short", "Пробный запуск"),
        ("recording", "Запись"),
        ("live", "Запись и защита"),
    ):
        window = plan[key]
        costs = demo(prices, plan, window)
        row = [title, str(window["vm_hours"]), str(window["disk_hours"])]
        row.extend(fmt(costs[k]) for k in ("compute", "storage", "total", "budget"))
        lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines)


def verify(folder: Path) -> None:
    data = read(folder / "assumptions.json")
    summary = score.verify(folder.parent / "explanations" / "context")
    page = (folder / "README.md").read_text(encoding="utf-8")
    if report(data) not in page or comparison(data, summary) not in page:
        raise ValueError("Cost tables changed. Compare with python3 -B -S -m tests.demo.tco")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--inputs", type=Path, default=ROOT / "assumptions.json")
    assumptions = read(cli.parse_args().inputs)
    print(report(assumptions))
    print()
    print(comparison(assumptions, score.verify(score.FOLDER / "context")))
