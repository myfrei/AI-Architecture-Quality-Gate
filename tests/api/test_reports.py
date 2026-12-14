"""Project the same internal impact results used by the local CLI."""

import json
import unittest
from copy import deepcopy
from pathlib import Path
from typing import Any
from uuid import uuid4

from examples.request import build

from archguard.api.reports import report
from archguard.ingest.config import SOURCES
from archguard.policy import TrustedManifest
from archguard.policy.engine import verify_request
from archguard.retrieval.impact import analyze
from archguard.retrieval.models import Fact, Projection, Routes

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"
MANIFEST = TrustedManifest.from_dict(json.loads((EXAMPLES / "quiz.json").read_text()))
ACTORS = json.loads((EXAMPLES / "services.json").read_text())


def _fact(document: str, subject: str, target: str) -> Fact:
    return Fact(
        str(uuid4()),
        str(uuid4()),
        str(uuid4()),
        document,
        1,
        1,
        (0, 0, 1, 1),
        "2. Правило CDC-01" if document == "adr-cdc" else "Private input",
        subject,
        SOURCES[document][1],
        target,
        "notification.outbox" if document == "adr-cdc" else None,
        1,
        True,
    )


def _raw(case: str = "P01", scope: str = "FULL") -> dict[str, Any]:
    public = (
        _fact("adr-cdc", "CDC-01", "status"),
        _fact("ownership", "notification", "notification.delivery"),
        _fact("ownership", "quiz", "quiz.attempt"),
    )
    sub = _fact("connector-table", "notification.status", "worker")
    write = _fact("delivery-flow", "worker", "notification.delivery")
    private = (sub, write, _fact("sockets", "WS-01", "gateway"))
    facts = public + private if scope == "FULL" else public
    view = Projection(
        scope,
        str(uuid4()),
        str(uuid4()),
        "r1",
        1,
        facts,
        "quiz",
        "quiz_" + scope.lower() + "_v1",
        frozenset(k for k, (label, _) in SOURCES.items() if scope == "FULL" or label == "TEAM"),
    )
    routes = Routes(((sub.id, write.id),), True) if scope == "FULL" else Routes()
    fields, changes = verify_request(MANIFEST, build(case))
    return analyze(MANIFEST, fields, changes, ACTORS, view, routes, [f.chunk_id for f in facts])


class ReportTests(unittest.TestCase):
    def test_examples_are_projected_without_mutating_the_internal_report(self) -> None:
        for case in json.loads((EXAMPLES / "cases.json").read_text()):
            for scope in ("FULL", "TEAM"):
                with self.subTest(case=case["id"], scope=scope):
                    raw = _raw(case["id"], scope)
                    original = deepcopy(raw)
                    key = uuid4()
                    public = report(key, raw)
                    self.assertEqual(raw, original)
                    self.assertEqual(public["review_id"], str(key))
                    self.assertEqual(public["status"], "DONE")
                    self.assertEqual(public["explanation_mode"], "TEMPLATE")
                    self.assertEqual(
                        public["verdict"], case["verdict"] if scope == "FULL" else raw["verdict"]
                    )
                    self.assertEqual(
                        public.get("capture_cycle"), case["cycle"] if scope == "FULL" else None
                    )
                    self.assertFalse(
                        {"context", "evidence", "deltas", "existing", "project_id", "base_sha"}
                        & public.keys()
                    )
                    for finding in public["findings"]:
                        self.assertFalse({"edges", "table"} & finding.keys())
                        if scope == "TEAM":
                            self.assertNotIn("path", finding)
                        for source in finding["sources"]:
                            self.assertEqual(
                                set(source), {"id", "document", "revision", "page", "bbox"}
                            )
                            self.assertIn(source["id"], {row["id"] for row in raw["evidence"]})

    def test_team_rebuilds_reason_and_drops_non_contract_fields(self) -> None:
        raw = _raw("P09", "TEAM")
        raw["context"] = [{"text": "private"}]
        raw["findings"][0].update(reason="private", trace="private")
        public = report(uuid4(), raw)
        self.assertNotIn("private", json.dumps(public))
        self.assertEqual(public["findings"][0]["file"], "services/worker/routes.json")
        self.assertEqual(public["findings"][0]["sources"], [])

    def test_team_rejects_closed_fields_and_links(self) -> None:
        for key in ("capture_cycle", "path", "edges", "rule", "document"):
            raw = _raw("P01", "TEAM")
            item = raw["findings"][0]
            if key == "document":
                item["sources"][0][key] = raw["evidence"][0][key] = "delivery-flow"
            elif key == "capture_cycle":
                raw[key] = "ABSENT"
            else:
                item[key] = "WS-01" if key == "rule" else []
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "^INVALID_REPORT$"):
                report(uuid4(), raw)

    def test_path_needs_evidence_for_both_graph_edges_and_a_real_change(self) -> None:
        for index, field, value in (
            (0, "line", 2),
            (0, "added", False),
            (1, "added", True),
            (1, "file", "cdc/other.json"),
            (2, "type", "WRITES"),
            (3, "from", "elsewhere"),
            (3, "assertion_id", str(uuid4())),
        ):
            raw = _raw()
            raw["findings"][0]["edges"][index][field] = value
            with self.subTest(index=index, field=field), self.assertRaises(ValueError):
                report(uuid4(), raw)
        raw = _raw()
        raw["deltas"][0]["topic_after"] = "other"
        with self.assertRaises(ValueError):
            report(uuid4(), raw)

    def test_invalid_or_inconsistent_source_cannot_be_cited(self) -> None:
        for key, value in (
            ("id", "not-a-uuid"),
            ("page", 0),
            ("revision", True),
            ("bbox", [0, 0, 0, 1]),
            ("bbox", [0, 0, 1, float("nan")]),
            ("bbox", [0, -1, 1, 1]),
            ("bbox", [0, False, 1, 1]),
        ):
            raw = _raw()
            raw["evidence"][0][key] = raw["findings"][0]["sources"][0][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                report(uuid4(), raw)
        raw = _raw()
        raw["findings"][0]["sources"][0]["page"] = 2
        with self.assertRaises(ValueError):
            report(uuid4(), raw)

    def test_verdict_and_diagnostic_cannot_contradict_findings(self) -> None:
        for case, field, value in (
            ("P01", "verdict", "PASS"),
            ("P01", "capture_cycle", "UNKNOWN"),
            ("P02", "capture_cycle", "PRESENT"),
            ("P03", "capture_cycle", "UNKNOWN"),
            ("P03", "verdict", "BLOCK"),
            ("P03", "verdict", "REVIEW"),
            ("U01", "verdict", "BLOCK"),
            ("U03", "verdict", "PASS"),
        ):
            raw = _raw(case)
            raw[field] = value
            with self.subTest(case=case, field=field), self.assertRaises(ValueError):
                report(uuid4(), raw)

    def test_malformed_findings_have_no_sensitive_public_exception(self) -> None:
        changes: tuple[dict[str, object], ...] = (
            {"file": "../private"},
            {"line": True},
            {"reason": "private\nlog"},
            {"reason": "a" * 801},
            {"rule": "private"},
            {"sources": []},
        )
        for change in changes:
            raw = _raw()
            raw["findings"][0].update(change)
            with (
                self.subTest(key=list(change)),
                self.assertRaisesRegex(ValueError, "^INVALID_REPORT$"),
            ):
                report(uuid4(), raw)
