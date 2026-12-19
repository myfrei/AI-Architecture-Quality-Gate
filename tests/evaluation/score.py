"""Reference labels and metrics. This module is never mounted in the trial container."""

from __future__ import annotations

from typing import Any

from examples.quiz.score import CASES, FACTS, REQUIRED, classify, fraction, labels

from .protocol import MODES, aliases, valid

# d1 is the lexicographically first include in the patched version, d3 its topic.
CYCLE_EDGES = ["d1", "d3", "F02", "F04"]
PATCH_IDS = {"P01": {"d1", "d2", "d3"}, **{c: {"d1", "d2"} for c in CASES[1:4]}}
KNOWN = set(FACTS)
Row = dict[str, Any]


def validate(rows: list[Row]) -> None:
    if len(rows) != len(CASES) * len(MODES):
        raise ValueError("Expected 36 observations")
    for i, case in enumerate(CASES):
        vector: list[str] = []
        for j, mode in enumerate(MODES):
            row = rows[i * len(MODES) + j]
            if set(row) != {"case", "mode", "sources", "complete", "answer"} or (
                row["case"],
                row["mode"],
            ) != (case, mode):
                raise ValueError("Unexpected observation index or fields")
            ids = row["sources"]
            if not aliases(ids) or set(ids) - KNOWN or len(ids) != len(set(ids)):
                raise ValueError("Invalid source aliases")
            if mode == "vector":
                vector = ids
            if (
                (mode == "diff" and ids)
                or (mode == "vector" and len(ids) != 4)
                or (mode == "graph" and ids[: len(vector)] != vector)
            ):
                raise ValueError("Inconsistent vector context")
            complete = case in PATCH_IDS and (
                mode == "graph" or {"F02", "F03", "F04", "F05"} <= set(ids)
            )
            if row["complete"] is not complete:
                raise ValueError("Inconsistent registry completeness")
            if row["answer"] is not None and not valid(row["answer"]):
                raise ValueError("Invalid answer")


def _arm(rows: list[Row], gold: dict[str, Row]) -> Row:
    pairs = []
    invalid = exact = 0
    hits = required = complete = cited = claims = invented = irrelevant = 0
    cycle_correct = grounded = edges = direction = position = paths = path_matches = 0
    cdc = {}
    for row in rows:
        case = row["case"]
        expected = gold[case]
        needed = set(REQUIRED[case])
        sources = set(row["sources"])
        invalid += row["answer"] is None
        answer = row["answer"] or {
            "decision": "REVIEW",
            "rule": "NONE",
            "citations": [],
            "cycle": "UNKNOWN",
            "edges": [],
        }
        pairs.append((expected["verdict"], answer["decision"]))
        exact += (answer["decision"], answer["rule"]) == (
            expected["verdict"],
            expected["rule"] or "NONE",
        )
        required += len(needed)
        hits += len(needed & sources)
        complete += needed <= sources
        path = answer["edges"]
        references = [x.removeprefix("-") for x in path]
        citations = set(answer["citations"]) | {x for x in references if x.startswith("F")}
        phantom = (citations - sources) | (set(references) - (sources | PATCH_IDS.get(case, set())))
        invented += len(phantom)
        irrelevant += len((citations & sources) - needed)
        claims += len(citations | set(references))
        cited += len(citations & sources & needed)
        if path or answer["cycle"] == "PRESENT":
            paths += 1
        edges += len(path)
        # Reversed IDs, non-edges and unavailable IDs cannot earn directional credit.
        directed = (sources & {"F02", "F03", "F04", "F05"}) | PATCH_IDS.get(case, set())
        direction += sum(edge in directed for edge in path)
        if case not in PATCH_IDS:
            continue
        present = expected["cycle"] == "PRESENT"
        target = CYCLE_EDGES if present else []
        position += sum(a == b and a in directed for a, b in zip(path, target, strict=False))
        correct = answer["cycle"] == expected["cycle"]
        path_valid = path == target and not phantom and (present or row["complete"])
        exact_cycle = correct and path_valid and needed == citations
        path_matches += present and correct and path_valid
        cycle_correct += correct
        grounded += exact_cycle
        cdc[case] = {
            "cycle_match": correct,
            "grounded": exact_cycle,
            "required_hits": len(needed & sources),
            "required": len(needed),
            "invented": len(phantom),
        }
    cdc_hits = sum(v["required_hits"] for v in cdc.values())
    cdc_needed = sum(v["required"] for v in cdc.values())
    return {
        **classify(pairs),
        "invalid": invalid,
        "verdict_and_rule_correct": exact,
        "retrieval": {
            "hits": hits,
            "required": required,
            "coverage": fraction(hits, required),
            "complete_cases": complete,
        },
        "citations": {
            "required_hits": cited,
            "coverage": fraction(cited, required),
            "claimed_ids": claims,
            "invented_ids": invented,
            "irrelevant_ids": irrelevant,
        },
        "cdc": {
            "cases": cdc,
            "cycle_correct": cycle_correct,
            "grounded_correct": grounded,
            "required_hits": cdc_hits,
            "required": cdc_needed,
            "coverage": fraction(cdc_hits, cdc_needed),
        },
        "paths": {
            "claimed": paths,
            "exact": path_matches,
            "claimed_edges": edges,
            "forward_edges": direction,
            "direction_precision": fraction(direction, edges),
            "correct_position": position,
            "edge_precision": fraction(position, edges),
        },
    }


def score(rows: list[Row]) -> Row:
    validate(rows)
    gold = {key: row for key, row in labels().items() if key in CASES}
    if len(gold) != 12 or sum(r["verdict"] == "BLOCK" for r in gold.values()) != 6:
        raise ValueError("Unexpected benchmark")
    return {mode: _arm([r for r in rows if r["mode"] == mode], gold) for mode in MODES}
