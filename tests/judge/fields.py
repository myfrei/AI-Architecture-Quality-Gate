"""Independent field extraction. Only the scorer gets the reference answer."""

import hashlib
import json
from collections import Counter
from pathlib import Path

from tests.judge.score import ENGINE, KEYS, MODEL, REVISION, ROOT, WEIGHTS, Pair, Row, pairs
from tests.load.score import require

SYSTEM = (
    "Выпиши из одного пояснения три значения без исправлений. "
    "target — полное имя целевой таблицы со схемой или маршрут WebSocket со слешем. "
    "rule — код правила после слова «Основание». page — целый номер после «стр.». "
    "Сохрани исходные символы. Верни только JSON."
)
SCHEMA = {
    "type": "object",
    "properties": {
        "target": {"type": "string"},
        "rule": {"type": "string"},
        "page": {"type": "integer"},
    },
    "required": ["target", "rule", "page"],
    "additionalProperties": False,
}


def tasks(folder: Path) -> list[Pair]:
    result = []
    for pair in pairs(folder):
        if pair.task == "comparison":
            result.extend(
                [
                    Pair(pair.case, "template", pair.first, ""),
                    Pair(pair.case, "model", pair.second, ""),
                ]
            )
        elif pair.task != "identity":
            result.append(Pair(pair.case, pair.task, pair.second, ""))
    return result


def request(task: Pair) -> Row:
    return {
        "model": "judge",
        "seed": 27,
        "temperature": 0,
        "max_tokens": 96,
        "stream": False,
        "chat_template_kwargs": {"enable_thinking": False},
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "fields", "strict": True, "schema": SCHEMA},
        },
        "messages": [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": task.first},
        ],
    }


def digest(task: Pair) -> str:
    return hashlib.sha256(
        json.dumps(request(task), sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def validate(reply: Row) -> None:
    require(
        set(reply) == {"target", "rule", "page"}
        and type(reply["page"]) is int
        and all(
            isinstance(reply[k], str) and 0 < len(reply[k]) <= 128 and reply[k].isprintable()
            for k in ("target", "rule")
        ),
        "Invalid extraction",
    )


def calculate(folder: Path, record: Row) -> Row:
    require(
        record["model"] == MODEL
        and record["revision"] == REVISION
        and record["weights"] == WEIGHTS
        and record["engine"] == ENGINE,
        "Unexpected judge",
    )
    work = tasks(folder)
    require(len(work) == len(record["rows"]), "Incomplete extraction")
    exact: Counter[str] = Counter()
    detected: Counter[str] = Counter()
    for task, row in zip(work, record["rows"], strict=True):
        require(
            set(row) == {"case", "task", "prompt_sha256", "values"}
            and row["case"] == task.case
            and row["task"] == task.task
            and row["prompt_sha256"] == digest(task),
            "Stale extraction",
        )
        values = row["values"]
        validate(values)
        target, wrong, rule, page = KEYS[task.case]
        reference = {"target": target, "rule": rule, "page": page}
        changes: dict[str, Row] = {
            "object": {"target": wrong},
            "rule": {"rule": "DB-01" if rule != "DB-01" else "WS-01"},
            "page": {"page": 7},
        }
        written = reference | changes.get(task.task, {})
        exact[task.task] += int(values == written)
        detected[task.task] += int((values != reference) == (task.task in changes))
    return {
        "requests": len(work),
        "per_task": len(KEYS),
        "copied_exactly": dict(exact),
        "correct_comparison": dict(detected),
    }


def verify(folder: Path = ROOT) -> Row:
    record = json.loads((folder / "fields.json").read_text())
    actual = calculate(folder, record)
    require(record["summary"] == actual, "Stale extraction summary")
    return actual


if __name__ == "__main__":
    print(json.dumps(verify(), indent=2))
