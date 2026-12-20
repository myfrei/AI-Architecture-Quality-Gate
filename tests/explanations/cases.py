"""Each block uses the same patches in both visibility scopes."""

import json
import random
from pathlib import Path

from examples.quiz.request import build, catalog, digest
from infra.projects import request
from tests.projects.acceptance import SQL, UPDATE, check_package

ROOT = Path(__file__).resolve().parents[2]
SCOPES = ("FULL", "TEAM")
BLOCKS = ("api1", "gguf1", "gguf2", "api2")


def cases() -> dict[str, dict[str, str]]:
    inputs = catalog()
    base = json.loads((ROOT / "examples/quiz/quiz.json").read_text())["base_files"]
    fixtures = json.loads((ROOT / "examples/quiz/cases.json").read_text())
    changes = {row["id"]: (row["file"], row["after"]) for row in fixtures}
    for name, parts in (("X01", ("P01", "P05", "P09")), ("X02", ("P05", "P06"))):
        head = {**base, **dict(changes[k] for k in parts)}
        diff = "".join(inputs[k]["diff"] for k in parts)
        inputs[name] = dict(build(parts[0]), head_sha=digest(head), diff=diff)
    orders = check_package(ROOT / "examples/orders", "orders")
    inputs["O01"] = request(orders, SQL, UPDATE, "Проверить изменение")
    return inputs


def sequence(block: str) -> list[tuple[str, str]]:
    keys = [(case, scope) for case in cases() for scope in SCOPES]
    random.Random(20261220).shuffle(keys)
    return keys if block.endswith("1") else keys[::-1]
