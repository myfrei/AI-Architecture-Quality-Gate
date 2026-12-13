"""Closed-set evaluation. Only stable aliases of the synthetic Quiz facts leave the scorer."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from pathlib import Path
from typing import Any

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"
CASES = tuple(f"P{n:02}" for n in range(1, 13))
UNKNOWN = ("U01", "U02", "U03")
TOPIC = "topic-only"
CONTROLS = {"missing-write": "UNKNOWN", "reversed-write": "ABSENT"}
DOCUMENTS = {
    "adr-cdc": "D01",
    "connector-table": "D02",
    "delivery-flow": "D03",
    "ownership": "D04",
    "sockets": "D05",
}

# Independent manual annotations: document, page, subject, predicate, object, qualifier.
FACTS = {
    "F01": ("adr-cdc", 1, "CDC-01", "APPLIES_TO", "status", "notification.outbox"),
    "F02": ("connector-table", 2, "notification.status", "CONSUMED_BY", "worker", None),
    "F03": ("connector-table", 2, "audit.events", "CONSUMED_BY", "auditor", None),
    "F04": ("delivery-flow", 1, "worker", "WRITES", "notification.delivery", None),
    "F05": ("delivery-flow", 1, "auditor", "WRITES", "audit.record", None),
    "F06": ("ownership", 1, "notification", "OWNS", "notification.outbox", None),
    "F07": ("ownership", 1, "notification", "OWNS", "notification.delivery", None),
    "F08": ("ownership", 1, "quiz", "OWNS", "quiz.attempt", None),
    "F09": ("ownership", 1, "audit", "OWNS", "audit.record", None),
    "F10": ("sockets", 1, "WS-01", "APPLIES_TO", "gateway", None),
}
REQUIRED = {
    "P01": ["F01", "F02", "F04"],
    "P02": ["F01", "F03", "F05"],
    "P03": ["F03", "F05"],
    "P04": ["F01", "F03", "F05"],
    "P05": ["F07"],
    "P06": ["F08"],
    "P07": ["F08"],
    "P08": ["F07"],
    **{f"P{i:02}": ["F10"] for i in range(9, 13)},
    "U01": ["F01"],
    "U02": [],
    "U03": [],
    TOPIC: ["F01", "F03", "F05"],
}
PATH = ["notification.delivery", "status", "notification.status", "worker", "notification.delivery"]
RELATIONS = ["CAPTURED_BY", "PUBLISHES", "CONSUMED_BY", "WRITES"]


def fixture_hash() -> str:
    files = ("cases.json", "quiz.json", "services.json")
    return hashlib.sha256(b"".join((EXAMPLES / name).read_bytes() for name in files)).hexdigest()


def target_hash() -> str:
    data = json.dumps([FACTS, REQUIRED], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def labels() -> dict[str, dict[str, Any]]:
    entries = json.loads((EXAMPLES / "cases.json").read_text(encoding="utf-8"))
    rows = {r["id"]: r for r in entries}
    if set(rows) != set(CASES + UNKNOWN) or len(entries) != len(rows):
        raise ValueError("Unexpected Quiz cases")
    rows[TOPIC] = {**rows["P01"], "cycle": "ABSENT"}
    return rows


def fact_key(document: str, fact: dict[str, Any]) -> str:
    signature = (
        document,
        fact["page"],
        fact["subject"],
        fact["predicate"],
        fact["object"],
        fact.get("qualifier"),
    )
    for key, fields in FACTS.items():
        if signature == fields:
            return key
        if signature == (*fields[:2], fields[4], fields[3], fields[2], fields[5]):
            return "reverse-" + key
    return "unmatched"


def fraction(n: int, d: int) -> float | None:
    return round(n / d, 6) if d else None


def classify(pairs: list[tuple[str, str]]) -> dict[str, Any]:
    cells = Counter(
        ("T" if (gold == "BLOCK") == (found == "BLOCK") else "F")
        + ("P" if found == "BLOCK" else "N")
        for gold, found in pairs
    )
    tp, fp, tn, fn = (cells[name] for name in ("TP", "FP", "TN", "FN"))
    abstained = sum(found == "REVIEW" for _, found in pairs)
    return {
        "n": len(pairs),
        "tp": tp,
        "fp": fp,
        "tn": tn,
        "fn": fn,
        "review": abstained,
        "review_rate": fraction(abstained, len(pairs)),
        "precision": fraction(tp, tp + fp),
        "recall": fraction(tp, tp + fn),
        "fpr": fraction(fp, fp + tn),
        "exact": sum(gold == found for gold, found in pairs),
    }


def score(raw: dict[str, Any]) -> dict[str, Any]:
    if raw["fixtures_sha256"] != fixture_hash() or raw["targets_sha256"] != target_hash():
        raise ValueError("Quiz inputs or targets changed")
    gold = labels()
    rows = raw["cases"]
    if set(rows) != set(gold) or set(raw["controls"]) != set(CONTROLS):
        raise ValueError("Incomplete evaluation")
    extracted = raw["extraction"]
    if set(extracted) != set(DOCUMENTS.values()):
        raise ValueError("Incomplete decoder run")
    observed = [item for doc in extracted.values() for item in doc["facts"]]
    correct = sum(
        alias in extracted[DOCUMENTS[fields[0]]]["facts"] for alias, fields in FACTS.items()
    )
    warnings = sum(doc["warnings"] for doc in extracted.values())
    extraction = {
        "expected": len(FACTS),
        "observed": len(observed),
        "correct": correct,
        "precision": fraction(correct, len(observed)),
        "recall": fraction(correct, len(FACTS)),
        "reversed": sum(item.startswith("reverse-") for item in observed),
        "warnings": warnings,
    }
    primary = classify([(gold[key]["verdict"], rows[key]["verdict"]) for key in CASES])
    unknown = sum(rows[k]["verdict"] == "REVIEW" for k in UNKNOWN)
    failures = []
    for key, row in rows.items():
        label = gold[key]
        target = REQUIRED[key]
        expected_path = key == "P01"
        if not (
            row["verdict"] == label["verdict"]
            and row["cycle"] == label["cycle"]
            and row["rules"] == ([label["rule"]] if label["rule"] else [])
            and row["replay_matches"]
            and row["location_ok"]
            and sorted(row["facts"]) == target
            and sorted(row["citations"]) == (target if row["verdict"] != "PASS" else [])
            and row["path"] == ("exact" if expected_path else "none")
            and row["edge_direction"] == ([True] * 4 if expected_path else [])
            and row["edge_proof"] == ([True] * 4 if expected_path else [])
        ):
            failures.append(key)
    for name, cycle in CONTROLS.items():
        if raw["controls"][name] != {"verdict": "BLOCK", "cycle": cycle, "path": False}:
            failures.append(name)
    if correct != len(observed) or correct != len(FACTS) or warnings:
        failures.append("extraction")
    cdc = CASES[:4]
    hits = sum(len(set(rows[k]["facts"]).intersection(REQUIRED[k])) for k in cdc)
    total = sum(len(REQUIRED[k]) for k in cdc)
    edges = [matched for key in cdc for matched in rows[key]["edge_direction"]]
    return {
        "gate": primary,
        "unknown": {
            "n": len(UNKNOWN),
            "review": unknown,
            "review_rate": fraction(unknown, len(UNKNOWN)),
        },
        "cdc": {
            "n": len(cdc),
            "cycle_correct": sum(rows[k]["cycle"] == gold[k]["cycle"] for k in cdc),
            "edges": len(edges),
            "correct_direction": sum(edges),
            "direction_precision": fraction(sum(edges), len(edges)),
            "correct_proof": sum(sum(rows[k]["edge_proof"]) for k in cdc),
            "required": total,
            "found": hits,
            "evidence_recall": fraction(hits, total),
            "unsupported_citations": sum(rows[k]["citations"].count("unverified") for k in cdc),
            "irrelevant_citations": sum(
                fact in FACTS and fact not in REQUIRED[k]
                for k in cdc
                for fact in rows[k]["citations"]
            ),
        },
        "extraction": extraction,
        "failures": sorted(failures),
    }
