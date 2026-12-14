import json
import unittest
from dataclasses import replace
from difflib import unified_diff
from pathlib import Path
from typing import Any
from unittest.mock import patch

from examples.request import build

from archguard.ingest.config import SOURCES
from archguard.policy import TrustedManifest, manifest_sha
from archguard.policy.engine import verify_request
from archguard.retrieval import graph
from archguard.retrieval.impact import analyze
from archguard.retrieval.models import Fact, Projection, Routes, Unavailable

HERE = Path(__file__).resolve().parents[2] / "examples"
MANIFEST = TrustedManifest.from_dict(json.loads((HERE / "quiz.json").read_text()))
ACTORS = json.loads((HERE / "services.json").read_text())
ADR = Fact(
    "1",
    "c1",
    "d1",
    "adr-cdc",
    1,
    1,
    (0, 0, 1, 1),
    "2. Правило CDC-01",
    "CDC-01",
    "APPLIES_TO",
    "status",
    "notification.outbox",
    1,
    False,
)
SUB = Fact(
    "2",
    "c2",
    "d2",
    "connector-table",
    1,
    2,
    (0, 0, 1, 1),
    "Топик и обработчик",
    "notification.status",
    "CONSUMED_BY",
    "worker",
    None,
    1,
    True,
)
WRITE = Fact(
    "3",
    "c3",
    "d3",
    "delivery-flow",
    1,
    1,
    (0, 0, 1, 1),
    "Запись",
    "worker",
    "WRITES",
    "notification.delivery",
    None,
    1,
    True,
)
FULL = Projection(
    "FULL",
    "fs",
    "fp",
    "full-v1",
    1,
    (ADR, SUB, WRITE),
    "quiz",
    "quiz_full_v1",
    frozenset(SOURCES),
)
TEAM = Projection(
    "TEAM",
    "ts",
    "tp",
    "team-v1",
    1,
    (ADR,),
    "quiz",
    "quiz_team_v1",
    frozenset({"adr-cdc", "ownership"}),
)
NO_ROUTES = Routes()


def check(
    case: str, view: Projection = FULL, paths: Routes = NO_ROUTES, ranked: tuple[str, ...] = ()
) -> dict[str, Any]:
    fields, changes = verify_request(MANIFEST, build(case))
    return analyze(MANIFEST, fields, changes, ACTORS, view, paths, list(ranked))


def update(
    manifest: TrustedManifest, updates: dict[str, str], view: Projection, paths: Routes
) -> dict[str, Any]:
    diff = "".join(
        line
        for path, after in updates.items()
        for line in unified_diff(
            [manifest.base_files[path] + "\n"],
            after.splitlines(True),
            fromfile="a/" + path,
            tofile="b/" + path,
        )
    )
    data = {
        **build("P01"),
        "base_sha": manifest.base_sha,
        "diff": diff,
        "head_sha": manifest_sha(
            {**manifest.base_files, **{k: v.rstrip("\n") for k, v in updates.items()}}
        ),
    }
    fields, changes = verify_request(manifest, data)
    return analyze(manifest, fields, changes, ACTORS, view, paths, [])


class ImpactTests(unittest.TestCase):
    def test_graph_not_similarity_decides_path(self) -> None:
        ranked = ("c3", "untrusted", "c2", "c3")
        result = check("P01", FULL, Routes(), ranked)
        self.assertEqual((result["verdict"], result["capture_cycle"]), ("BLOCK", "UNKNOWN"))
        self.assertNotIn("path", result["findings"][0])
        self.assertEqual([f["id"] for f in result["context"]], ["c3", "c2"])
        proof = check("P01", FULL, Routes((("2", "3"),), True))
        self.assertEqual(proof["capture_cycle"], "PRESENT")
        self.assertEqual(len(proof["findings"][0]["edges"]), 4)
        self.assertEqual([f["id"] for f in proof["evidence"]], ["c1", "c2", "c3"])

    def test_withdrawn_approval_and_partial_registries(self) -> None:
        with patch.object(graph, "_read", return_value=[]):
            for view in (
                replace(FULL, facts=(ADR, SUB)),
                replace(FULL, facts=(ADR, SUB, replace(WRITE, expected=2))),
                replace(FULL, facts=(ADR, SUB, replace(WRITE, exhaustive=False))),
            ):
                paths = graph.routes(view, ["audit.events"])
                self.assertEqual(check("P02", view, paths)["capture_cycle"], "UNKNOWN")
                self.assertEqual(check("P03", view, paths)["verdict"], "REVIEW")
            absent = graph.routes(FULL, ["audit.events"])
            self.assertEqual(check("P02", FULL, absent)["capture_cycle"], "ABSENT")
            self.assertEqual(check("P02", FULL, absent)["verdict"], "BLOCK")
            self.assertEqual(check("P03", FULL, absent)["verdict"], "PASS")

    def test_reversed_arrow_removes_path(self) -> None:
        reversed_arrow = replace(WRITE, subject=WRITE.object, object=WRITE.subject)
        view = replace(FULL, facts=(ADR, SUB, reversed_arrow))
        with patch.object(graph, "_read", return_value=[]):
            paths = graph.routes(view, ["notification.status"])
            self.assertEqual(check("P01", view, paths)["capture_cycle"], "ABSENT")
            incomplete = graph.routes(FULL, ["notification.status"])
            self.assertEqual(check("P01", FULL, incomplete)["capture_cycle"], "UNKNOWN")

    def test_scope_and_rule_binding(self) -> None:
        with self.assertRaises(Unavailable):
            replace(TEAM, facts=(ADR, SUB))
        for fact in (
            replace(ADR, revision=2),
            replace(ADR, qualifier="other.table"),
            replace(ADR, text="3. Правило CDC-01"),
        ):
            result = check("P01", replace(TEAM, facts=(fact,)))
            self.assertEqual(result["verdict"], "REVIEW")
            self.assertFalse(result["evidence"])
        with patch.object(graph, "_read") as read:
            self.assertEqual(graph.routes(TEAM, ["notification.status"]), Routes())
            read.assert_not_called()
        result = check("P01", TEAM, ranked=("c3", "c2"))
        self.assertEqual(result["verdict"], "BLOCK")
        self.assertNotIn("capture_cycle", result)
        self.assertNotIn("worker", json.dumps(result))
        self.assertFalse(result["context"])

    def test_topic_only_delta_and_existing_cycle(self) -> None:
        path = "cdc/status.json"
        earlier = '{"include":["notification.delivery"],"topic":"audit.events"}'
        base = replace(MANIFEST, base_files={**MANIFEST.base_files, path: earlier})
        current = '{\n "include":["notification.delivery"],\n "topic":"notification.status"\n}\n'
        routes = Routes((("2", "3"),), True)
        result = update(base, {path: current}, FULL, routes)
        self.assertEqual((result["capture_cycle"], result["verdict"]), ("PRESENT", "REVIEW"))
        self.assertEqual(result["findings"][0]["line"], 3)
        self.assertFalse(result["findings"][0]["edges"][0]["added"])
        self.assertTrue(result["findings"][0]["edges"][1]["added"])
        self.assertEqual(result["existing"][0]["table"], "notification.delivery")
        baseline = replace(
            base,
            base_files={
                **base.base_files,
                path: earlier.replace("audit.events", "notification.status"),
            },
        )
        repeated = update(baseline, {path: current}, FULL, routes)
        self.assertEqual((repeated["capture_cycle"], repeated["verdict"]), ("ABSENT", "PASS"))

    def test_mixed_patch_keeps_uncertainty_and_block(self) -> None:
        result = update(
            MANIFEST,
            {
                "cdc/status.json": '{"include":["notification.delivery"],"topic":"notification.status"}\n',
                "services/quiz/update.sql": "UPDATE mystery.row SET score = 2\n",
            },
            FULL,
            Routes((("2", "3"),), True),
        )
        self.assertEqual(result["verdict"], "BLOCK")
        self.assertEqual([f["outcome"] for f in result["findings"]], ["VIOLATION", "UNCERTAIN"])

    def test_bad_path_response_and_path_limit_cannot_prove_absence(self) -> None:
        for rows in ([["2", "bad"]], [["2", "3"]] * 129):
            with patch.object(graph, "_read", return_value=rows):
                paths = graph.routes(FULL, ["notification.status"])
                self.assertEqual(paths, Routes())
                self.assertEqual(check("P01", FULL, paths)["capture_cycle"], "UNKNOWN")
