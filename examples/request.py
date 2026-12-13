"""Generate one review request without passing evaluation labels to the policy engine."""

import argparse
import difflib
import hashlib
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent


def digest(files: dict[str, str]) -> str:
    data = json.dumps(files, sort_keys=True, separators=(",", ":")).encode("ascii")
    return hashlib.sha256(data).hexdigest()


def build(case_id: str) -> dict[str, str]:
    manifest = json.loads((HERE / "quiz.json").read_text(encoding="utf-8"))
    cases = json.loads((HERE / "cases.json").read_text(encoding="utf-8"))
    case = next((row for row in cases if row["id"] == case_id), None)
    if case is None:
        raise ValueError("Ожидается P01–P12 или U01–U03.")
    base = manifest["base_files"]
    path = case["file"]
    head = {**base, path: case["after"]}
    diff = difflib.unified_diff(
        [line + "\n" for line in base[path].split("\n")],
        [line + "\n" for line in head[path].split("\n")],
        fromfile=f"a/{path}",
        tofile=f"b/{path}",
    )
    return {
        "project_id": manifest["project_id"],
        "base_sha": digest(base),
        "head_sha": digest(head),
        "task": "Проверить изменение конфигурации или записи данных в сервисе уведомлений.",
        "diff": "".join(diff),
    }


def catalog() -> dict[str, dict[str, str]]:
    """Export the inputs for the public demo, without evaluator metadata."""
    cases = json.loads((HERE / "cases.json").read_text(encoding="utf-8"))
    return {case["id"]: build(case["id"]) for case in cases}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Собрать синтетический запрос ArchGuard.")
    parser.add_argument("case_id", metavar="ID")
    try:
        request = build(parser.parse_args().case_id)
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(request))
