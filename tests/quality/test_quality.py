import hashlib
import json
import unittest
from typing import Any
from unittest.mock import Mock
from uuid import uuid4

from examples.request import build
from tests.quality.check_quality import change_topic, compare_path, controls, observation
from tests.quality.score import (
    DOCUMENTS,
    FACTS,
    PATH,
    TOPIC,
    classify,
    fact_key,
    fixture_hash,
    labels,
    score,
    target_hash,
)
from tests.retrieval.test_impact import ACTORS, MANIFEST

from archguard.api.reports import report
from archguard.ingest.config import SOURCES
from archguard.policy.engine import verify_request
from archguard.retrieval.impact import analyze
from archguard.retrieval.models import Fact, Projection, Routes


def sample() -> dict[str, Any]:
    facts = {}
    extraction: dict[str, Any] = {}
    for key, (doc, page, actor, predicate, target, qualifier) in FACTS.items():
        facts[key] = Fact(
            str(uuid4()),
            str(uuid4()),
            str(uuid4()),
            doc,
            1,
            page,
            (0.0, 0.1, 0.8, 0.9),
            "2. private text",
            actor,
            predicate,
            target,
            qualifier,
            sum(f[0] == doc for f in FACTS.values()),
            True,
        )
        extraction.setdefault(DOCUMENTS[doc], {"facts": [], "warnings": 0})["facts"].append(key)
    view = Projection(
        "FULL",
        "test",
        "synthetic",
        "revision",
        1,
        tuple(facts.values()),
        "quiz",
        "quiz_full_v1",
        frozenset(SOURCES),
    )
    routes = Routes(((facts["F02"].id, facts["F04"].id), (facts["F03"].id, facts["F05"].id)), True)
    approved = {
        f.id: {
            **f.reference(),
            "subject": f.subject,
            "object": f.object,
            "predicate": f.predicate,
            "qualifier": f.qualifier,
        }
        for f in view.facts
    }
    demo = Mock()
    demo.call.return_value = b"fixture"
    crops = {k: (list(f.bbox), hashlib.sha256(b"fixture").digest()) for k, f in facts.items()}
    rows = {}
    for case, label in labels().items():
        fields, changes = verify_request(MANIFEST, change_topic() if case == TOPIC else build(case))
        result = analyze(MANIFEST, fields, changes, ACTORS, view, routes, [])
        body = report(uuid4(), result)
        links = {(body["review_id"], f.chunk_id): (f.id, f.chunk_id) for f in view.facts}
        decision = {
            "verdict": result["verdict"],
            "cycle": result.get("capture_cycle"),
            "evidence": result["evidence"],
            "paths": [f["edges"] for f in result["findings"] if "edges" in f],
            "rules": [f["rule"] for f in result["findings"] if "rule" in f],
        }
        rows[case] = observation(demo, label["file"], body, decision, approved, links, crops)
    return {
        "fixtures_sha256": fixture_hash(),
        "targets_sha256": target_hash(),
        "cases": rows,
        "controls": controls(),
        "extraction": extraction,
    }


class QualityTests(unittest.TestCase):
    def test_primary_excludes_uncertain_cases_and_controls(self) -> None:
        raw = sample()
        actual = score(raw)
        self.assertEqual(actual["failures"], [])
        self.assertEqual(actual["gate"]["n"], 12)
        self.assertEqual(actual["gate"]["tp"], 6)
        self.assertEqual(actual["gate"]["tn"], 6)
        self.assertEqual(actual["unknown"]["review"], 3)
        self.assertEqual(actual["cdc"]["found"], 11)
        self.assertEqual(actual["cdc"]["correct_direction"], 4)
        self.assertEqual(actual["extraction"]["correct"], 10)
        self.assertNotIn("private text", json.dumps(raw))
        self.assertNotIn("review_id", json.dumps(raw))

    def test_no_block_is_not_the_same_as_a_correct_answer(self) -> None:
        predicted = classify([("BLOCK", "REVIEW"), ("PASS", "REVIEW")])
        self.assertEqual((predicted["fn"], predicted["tn"], predicted["exact"]), (1, 1, 0))
        self.assertEqual(predicted["review_rate"], 1)
        self.assertIsNone(predicted["precision"])
        self.assertIsNone(classify([])["recall"])
        self.assertIsNone(classify([("BLOCK", "PASS")])["fpr"])

    def test_topic_keeps_the_table_delta(self) -> None:
        _, p01 = verify_request(MANIFEST, build("P01"))
        _, control = verify_request(MANIFEST, change_topic())
        after = json.loads(p01[0].after)
        self.assertEqual(json.loads(control[0].after), {**after, "topic": "audit.events"})
        self.assertEqual(controls()["missing-write"]["cycle"], "UNKNOWN")
        self.assertEqual(controls()["reversed-write"]["cycle"], "ABSENT")

    def test_wrong_direction_missing_proof_and_unmatched_reference_fail(self) -> None:
        raw = sample()
        row = raw["cases"]["P01"]
        row["edge_direction"][3] = False
        row["edge_proof"][2] = False
        row["citations"][0] = "unverified"
        row["facts"].pop()
        actual = score(raw)
        self.assertEqual(actual["failures"], ["P01"])
        self.assertEqual(actual["cdc"]["direction_precision"], 0.75)
        self.assertEqual(actual["cdc"]["unsupported_citations"], 1)
        self.assertEqual(actual["cdc"]["found"], 10)

    def test_internal_ids_and_visible_directions_both_bind_the_path(self) -> None:
        from tests.retrieval.test_impact import FULL, check

        proof = check("P01", FULL, Routes((("2", "3"),), True))
        edges = proof["findings"][0]["edges"]
        refs = {"2": "F02", "3": "F04"}
        self.assertEqual(compare_path([PATH], [edges], refs)["edge_proof"], [True] * 4)
        edges[-1]["assertion_id"] = "2"
        self.assertFalse(compare_path([PATH], [edges], refs)["edge_proof"][-1])
        self.assertFalse(any(compare_path([PATH[::-1]], [edges], refs)["edge_direction"]))

    def test_decoding_duplicates_and_reversals_are_not_true_positives(self) -> None:
        raw = sample()
        reversed_write = {
            "page": 1,
            "subject": "notification.delivery",
            "predicate": "WRITES",
            "object": "worker",
        }
        raw["extraction"]["D03"]["facts"] = [
            fact_key("delivery-flow", reversed_write),
            "F05",
            "F05",
        ]
        actual = score(raw)
        self.assertEqual(actual["extraction"]["reversed"], 1)
        self.assertEqual(actual["extraction"]["correct"], 9)
        self.assertEqual(actual["extraction"]["recall"], 0.9)
        self.assertEqual(actual["failures"], ["extraction"])

    def test_replay_rejects_missing_or_changed_cases(self) -> None:
        raw = sample()
        with self.assertRaises(ValueError):
            score({**raw, "fixtures_sha256": "0" * 64})
        del raw["cases"]["U03"]
        with self.assertRaises(ValueError):
            score(raw)
