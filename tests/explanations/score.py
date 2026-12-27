"""Compare the assigned profiles first, then separate calls, fallback and abstentions."""

import argparse
import hashlib
import json
import math
import re
from collections import Counter
from copy import deepcopy
from pathlib import Path
from statistics import mean, median
from typing import Any

from tests.explanations.cases import BLOCKS, ROOT, cases, sequence
from tests.load.score import require

from archguard.agent import explanation

Row = dict[str, Any]
FOLDER = ROOT / "docs/explanations"
# Object changed by the synthetic patch, indexed by case and path within compound cases.
OBJECTS = {
    "cdc/status.json": "notification.delivery",
    "services/quiz/update.sql": "notification.delivery",
    "services/notification/update.sql": "quiz.attempt",
    "apps/checkout/sql/change.sql": "billing.invoice",
    "services/worker/routes.json": "/status",
}
POLICY = {"CDC-01": "adr-cdc", "DB-01": "ownership", "WS-01": "sockets"}


def reasons(report: Row) -> list[str]:
    return [f["reason"] for f in report["findings"]]


def proof(report: Row) -> Row:
    """Every normalized report field except mode and explanation must match."""
    data = deepcopy(report)
    del data["explanation_mode"]
    for finding in data["findings"]:
        del finding["reason"]
    return data


def fixed(report: Row, *, case: str | None = None) -> list[str] | None:
    """Offline counterfactual. Use the same phrases and guard, without any LLM ordering."""
    template = deepcopy(report)
    visible = set()
    for item in template["findings"]:
        for ref in item["sources"]:
            if ref["document"] == "owners":  # Orders maps ownership to this public key.
                ref["document"] = "ownership"
            visible.add(ref["document"])
            ref["id"] = ref["png_sha256"]
    roles = frozenset(visible)
    if explanation.prepare(template, visible_roles=roles) is None:
        return None
    _, claims = explanation._plan(template, roles)
    draft = [{"code": c.code, "facts": c.refs} for c in claims]
    ordered = explanation.render(template, json.dumps({"explanation": draft}), visible_roles=roles)
    require(ordered["explanation_mode"] == "MODEL", "Control did not pass the same guard")
    if case is not None:
        # The control gets the same verified target as both arms. Never use a
        # model answer to derive this independent reference from the fixture.
        checked = deepcopy(template)
        for finding in checked["findings"]:
            if finding["outcome"] == "VIOLATION":
                field = "route" if finding["rule"] == "WS-01" else "table"
                finding[field] = target_name(case, finding)
        ordered = explanation.with_context(ordered, checked)
    return reasons(ordered)


def target_name(case: str, finding: Row) -> str:
    return "/updates" if case == "P10" else OBJECTS[finding["file"]]


def markers(case: str, finding: Row, text: str) -> Counter[str]:
    rule = finding["rule"]
    source = next(s for s in finding["sources"] if s["document"] in (POLICY[rule], "owners"))
    target = target_name(case, finding)
    return Counter(
        findings=1,
        characters=len(text),
        object_named=int(target in text),
        rule_and_page=int(f"{rule}, стр. {source['page']}." in text),
    )


def distribution(values: list[int]) -> Row:
    if not values:
        return {"n": 0}
    return {
        "n": len(values),
        "mean_ms": round(mean(values) / 1000, 3),
        "p50_ms": round(median(values) / 1000, 3),
        "p95_ms": round(sorted(values)[math.ceil(len(values) * 0.95) - 1] / 1000, 3),
    }


def paired(pairs: list[tuple[int, int]]) -> Row:
    return {
        "api": distribution([a for a, _ in pairs]),
        "gguf": distribution([b for _, b in pairs]),
        "delta": distribution([b - a for a, b in pairs]),
    }


def calculate(folder: Path) -> Row:
    inputs = cases()
    fixture = json.loads((ROOT / "examples/quiz/cases.json").read_text())
    verdicts = {c["id"]: c["verdict"] for c in fixture}
    verdicts.update(X01="BLOCK", X02="BLOCK", O01="BLOCK")
    baseline: dict[tuple[str, str], Row] = {}
    environment = None
    model = None
    fingerprints = {}
    runs: dict[str, dict[tuple[str, str], Row]] = {}
    for block in BLOCKS:
        raw = (folder / (block + ".json")).read_bytes()
        fingerprints[block] = hashlib.sha256(raw).hexdigest()
        data = json.loads(raw)
        require(data["block"] == block, "Mislabelled block")
        env = data["environment"]
        if block.startswith("gguf"):
            identity = [env.pop("model"), env["images"].pop("llm")]
            if model is None:
                model = identity
            require(model == identity, "Model changed")
        if environment is None:
            environment = env
        require(env == environment and "llm" not in env["images"], "Stack changed")
        runs[block] = {}
        for (case, scope), row in zip(sequence(block), data["rows"], strict=True):
            r = row["report"]
            require(row["case"] == case and r["scope"] == scope, "Unexpected block order")
            require(type(row["elapsed_us"]) is int and row["elapsed_us"] > 0, "Invalid duration")
            require(
                r["status"] == "DONE" and r["head_sha"] == inputs[case]["head_sha"], "Wrong patch"
            )
            hidden = scope == "TEAM" and case in {"P09", "P10", "P11", "P12"}
            require(r["verdict"] == ("REVIEW" if hidden else verdicts[case]), "Wrong verdict")
            mode = r["explanation_mode"]
            require(mode in {"TEMPLATE", "MODEL"}, "Unknown explanation mode")
            for finding in r["findings"]:
                for ref in finding["sources"]:
                    require(re.fullmatch("[a-f0-9]{64}", ref["png_sha256"]), "Missing crop digest")
                    if scope == "TEAM":
                        require(
                            ref["document"] in {"adr-cdc", "owners", "ownership"},
                            "Restricted reference",
                        )
                if scope == "TEAM":
                    require(
                        "path" not in finding and finding.get("rule") != "WS-01",
                        "Unexpected TEAM finding",
                    )
            if scope == "TEAM":
                require("capture_cycle" not in r, "Unexpected TEAM path")
            expected = baseline.setdefault((case, scope), r)
            require(proof(r) == proof(expected), "Decision or evidence changed")
            if mode == "TEMPLATE":
                require(r == expected, "Template changed")
            runs[block][case, scope] = row

    all_pairs: list[tuple[int, int]] = []
    attempted: list[tuple[int, int]] = []
    skipped: list[tuple[int, int]] = []
    counts: Counter[str] = Counter(MODEL=0, TEMPLATE=0, same_as_fixed=0)
    texts: dict[str, Counter[str]] = {key: Counter() for key in ("api", "gguf", "fixed")}
    differences = []
    for key, original in baseline.items():
        case, scope = key
        named = environment is not None and environment.get("context") == "verified-target-v2"
        control = fixed(original, case=case if named else None)
        template = reasons(original)
        for n in ("1", "2"):
            a, b = runs["api" + n][key], runs["gguf" + n][key]
            r = b["report"]
            mode = r["explanation_mode"]
            require(
                a["steps"] == [["guard", "TEMPLATE"]] and a["report"] == original, "Wrong baseline"
            )
            pair = a["elapsed_us"], b["elapsed_us"]
            all_pairs.append(pair)
            counts[r["verdict"]] += 1
            if control is None:
                require(b["steps"] == a["steps"] and r == original, "Unexpected generation")
                skipped.append(pair)
                continue
            require(b["steps"] == [["explain", None], ["guard", mode]], "Missing explanation step")
            attempted.append(pair)
            counts[mode] += 1
            actual = reasons(r)
            if mode == "MODEL":
                require(actual != template, "Unchanged model text")
                counts["same_as_fixed"] += actual == control
                if actual != control:
                    differences.append([case, scope, n])
            for f, old, new, ordered in zip(
                original["findings"], template, actual, control, strict=True
            ):
                for name, text in (("api", old), ("gguf", new), ("fixed", ordered)):
                    texts[name].update(markers(case, f, text))
        counts["repeat_identical"] += runs["gguf1"][key]["report"] == runs["gguf2"][key]["report"]
    return dict(
        sha256=fingerprints,
        unique=len(baseline),
        attempted_delta_us=sum(b - a for a, b in attempted),
        skipped_delta_us=sum(b - a for a, b in skipped),
        counts=dict(counts),
        differences=differences,
        all_pairs=paired(all_pairs),
        attempted=paired(attempted),
        skipped=paired(skipped),
        text={key: dict(c) for key, c in texts.items()},
    )


def verify(folder: Path) -> Row:
    result = calculate(folder)
    require(result == json.loads((folder / "summary.json").read_text()), "Stale explanation scores")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", nargs="?", type=Path, default=FOLDER)
    print(json.dumps(calculate(parser.parse_args().folder), indent=2, ensure_ascii=False))
