"""Time a short, blinded reading exercise locally. Never persist what a reader typed."""

import argparse
import json
import time
from pathlib import Path
from statistics import median

from tests.explanations.cases import cases
from tests.explanations.score import FOLDER, POLICY, Row, target_name, verify
from tests.load.score import require

# For a pair of readers each patch appears once per mode and once per person.
TASKS = ("P05", "P02", "P09", "P06", "P01", "P10")


def variant(form: int, index: int) -> str:
    return ("api", "gguf")[(form - 1 + index) % 2]


def run(form: int, output: Path) -> None:
    require(not output.exists(), "Choose a new output file")
    current = FOLDER / "context"
    verify(current)
    inputs = cases()
    cards = {}
    for mode in ("api", "gguf"):
        for item in json.loads((current / f"{mode}1.json").read_text())["rows"]:
            if item["report"]["scope"] == "FULL" and item["case"] in TASKS:
                cards[mode, item["case"]] = item["report"]["findings"][0]
    print("Шесть замечаний. Найдите таблицу или маршрут и документ, подтверждающий запрет.")
    print("Введите их через пробел, например shop.items registry. Если не знаете, введите -.")
    observations = []
    for idx, case in enumerate(TASKS):
        f = cards[variant(form, idx), case]
        sources = ", ".join(f"{s['document']} (стр. {s['page']})" for s in f["sources"])
        prompt = f"{inputs[case]['diff']}\n{f['rule']}  {f['reason']}\nДокументы: {sources}"
        input(f"\nЗадание {idx + 1} из {len(TASKS)}. Нажмите Enter, чтобы начать.")
        start = time.monotonic_ns()
        print(prompt, flush=True)
        reply = input("Объект и документ > ").strip().split()
        elapsed = (time.monotonic_ns() - start) // 1000000
        answer = [target_name(case, f), POLICY[f["rule"]]]
        observations.append(dict(case=case, correct=reply == answer, ms=elapsed))
    with output.open("x", encoding="utf-8") as out:
        json.dump(
            {"form": form, "context": "verified-target-v2", "answers": observations}, out, indent=2
        )
        out.write("\n")
    print("Готово. Сохранены версия опыта, номер формы, код задания, правильность и время.")


def compare(sessions: list[Row]) -> Row:
    require(sorted(s["form"] for s in sessions) == [1, 2], "Use one complete pair of forms")
    require(len({s.get("context", "original") for s in sessions}) == 1, "Different study versions")
    by_mode: dict[str, list[Row]] = {"api": [], "gguf": []}
    for session in sessions:
        for idx, (case, answer) in enumerate(zip(TASKS, session["answers"], strict=True)):
            require(answer["case"] == case and type(answer["correct"]) is bool, "Invalid answer")
            require(type(answer["ms"]) is int and answer["ms"] > 0, "Invalid reading time")
            by_mode[variant(session["form"], idx)].append(answer)
    return {
        name: dict(
            n=len(rows),
            correct=sum(x["correct"] for x in rows),
            median_ms=median(x["ms"] for x in rows),
        )
        for name, rows in by_mode.items()
    }


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action", choices=("1", "2", "compare"))
    cli.add_argument("files", nargs="+", type=Path)
    args = cli.parse_args()
    if args.action == "compare":
        print(json.dumps(compare([json.loads(p.read_text()) for p in args.files]), indent=2))
    elif len(args.files) == 1:
        run(int(args.action), args.files[0])
    else:
        cli.error("One file per reader")
