"""Exercise the agent's typed retrieval rounds without a database or model download."""

import json
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

from examples.quiz.request import build
from tests.projects.fixtures import demo

from archguard.ingest.config import SOURCES
from archguard.policy import InvalidInput, manifest_sha
from archguard.retrieval.models import Fact, Projection, Unavailable

try:
    from archguard.agent import tools
    from archguard.retrieval import graph, store
    from archguard.retrieval.reviewer import Reviewer
except ModuleNotFoundError as exc:
    if exc.name not in {"psycopg", "numpy", "onnxruntime", "tokenizers"}:
        raise
    raise unittest.SkipTest("Requires reviewer dependencies") from exc


HERE = Path(__file__).resolve().parents[2] / "examples/quiz"


def fact(doc: str, subject: str, predicate: str, target: str) -> Fact:
    key = f"{doc}-{target}"
    return Fact(
        key,
        "chunk-" + key,
        "document-" + doc,
        doc,
        1,
        1,
        (0, 0, 1, 1),
        "2. Правило CDC-01" if doc == "adr-cdc" else doc,
        subject,
        predicate,
        target,
        "notification.outbox" if doc == "adr-cdc" else None,
        1,
        True,
    )


ADR = fact("adr-cdc", "CDC-01", "APPLIES_TO", "status")
SUB = fact("connector-table", "notification.status", "CONSUMED_BY", "worker")
WRITE = fact("delivery-flow", "worker", "WRITES", "notification.delivery")
OWNERS = (
    fact("ownership", "notification", "OWNS", "notification.delivery"),
    fact("ownership", "quiz", "OWNS", "quiz.attempt"),
)
SOCKETS = fact("sockets", "WS-01", "APPLIES_TO", "gateway")
FULL = Projection(
    "FULL",
    "fs",
    "fp",
    "full-v1",
    1,
    (ADR, SUB, WRITE, *OWNERS, SOCKETS),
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
    (ADR, *OWNERS),
    "quiz",
    "quiz_team_v1",
    frozenset({"adr-cdc", "ownership"}),
)


class ToolTests(unittest.TestCase):
    def setUp(self) -> None:
        reviewer = Reviewer(demo())
        self.encoder = Mock()
        self.rank = Mock(return_value=[])
        reviewer.__dict__.update(encoder=self.encoder, reranker=Mock(rank=self.rank))
        self.runner = tools.Tools(reviewer)
        self.connect = self.enterContext(patch.object(tools, "connect"))
        self.load = self.enterContext(patch.object(store, "load", return_value=FULL))
        self.nearest = self.enterContext(
            patch.object(
                store, "nearest", side_effect=lambda v, _: {f.chunk_id: f.text for f in v.facts}
            )
        )
        self.verified = self.enterContext(patch.object(graph, "verified", side_effect=lambda v: v))
        # Keep the actual route completeness checks in graph.routes.
        self.paths = self.enterContext(
            patch.object(
                graph,
                "_read",
                side_effect=lambda _, v, topics: (
                    [[SUB.id, WRITE.id]] if SUB.subject in topics else []
                ),
            )
        )

    def review(
        self, case: str | dict[str, str], view: Projection = FULL
    ) -> tuple[dict[str, Any], list[tools.Plan]]:
        self.load.return_value = view
        parsed = self.runner.parse(build(case) if isinstance(case, str) else case, view.scope)
        plans = []
        focus = None
        for _ in range(2):
            search = self.runner.retrieve(parsed, focus)
            ranked = self.runner.rerank(search)
            plan = self.runner.plan(parsed, search, ranked, focus)
            plans.append(plan)
            result = self.runner.call(parsed, search, plan) if plan.tools else tools.Result()
            focus = self.runner.verify(parsed, search, plan, result)
            if focus is None:
                return self.runner.decide(parsed, search, ranked, result), plans
        self.fail("More than two retrieval attempts")

    def test_all_reference_verdicts_even_with_no_ranked_hits(self) -> None:
        for case in json.loads((HERE / "cases.json").read_text()):
            with self.subTest(case=case["id"]):
                report, plans = self.review(case["id"])
                self.assertEqual(report["verdict"], case["verdict"])
                self.assertEqual(report.get("capture_cycle"), case["cycle"])
                if case["id"] != "P01":
                    self.assertEqual(len(plans), 1)

    def test_targeted_retry_after_finding_consumer(self) -> None:
        report, plans = self.review("P01")
        self.assertEqual(plans, [tools.Plan(("CDC",), None), tools.Plan(("CDC",), "WRITES")])
        self.assertEqual(
            [c.args[0].facts for c in self.nearest.call_args_list], [(ADR, SUB), (WRITE,)]
        )
        self.assertIn("worker", self.encoder.query.call_args.args[0])
        self.assertEqual(self.rank.call_count, 2)
        self.paths.assert_called_once()
        self.assertEqual(report["capture_cycle"], "PRESENT")
        self.assertEqual(len(report["findings"][0]["path"]), 5)

    def test_one_retry_for_the_whole_patch_retains_all_mandatory_sources(self) -> None:
        request = build("P01")
        request["diff"] += build("P05")["diff"] + build("P09")["diff"]
        head = dict(self.runner.reviewer.manifest.base_files)
        for case in json.loads((HERE / "cases.json").read_text()):
            if case["id"] in {"P01", "P05", "P09"}:
                head[case["file"]] = case["after"]
        request["head_sha"] = manifest_sha(head)
        report, plans = self.review(request)
        self.assertEqual(len(plans), 2)
        self.assertEqual(plans[0].tools, ("CDC", "OWNERSHIP", "SOCKETS"))
        self.assertEqual(
            {finding["rule"] for finding in report["findings"]},
            {"CDC-01", "DB-01", "WS-01"},
        )
        self.assertIn("notification.delivery", self.encoder.query.call_args_list[0].args[0])
        self.assertNotIn("delivered = true", self.encoder.query.call_args_list[0].args[0])

    def test_retry_without_a_verified_write_cannot_grant_pass_or_invent_a_path(self) -> None:
        self.verified.side_effect = lambda v: replace(
            v, facts=tuple(f for f in v.facts if f != WRITE)
        )
        for case, verdict in (("P03", "REVIEW"), ("P01", "BLOCK")):
            topic = "audit.events" if case == "P03" else SUB.subject
            view = replace(FULL, facts=(ADR, replace(SUB, subject=topic), WRITE))
            report, plans = self.review(case, view)
            self.assertEqual(len(plans), 2)
            self.assertEqual(report["capture_cycle"], "UNKNOWN")
            self.assertEqual(report["verdict"], verdict)
            self.assertFalse(any("path" in f for f in report["findings"]))

    def test_no_retry_without_another_source(self) -> None:
        report, plans = self.review("P01", replace(FULL, facts=(ADR, SUB)))
        self.assertEqual(len(plans), 1)
        self.assertEqual(report["capture_cycle"], "UNKNOWN")
        self.assertEqual(report["verdict"], "BLOCK")

    def test_team_socket_uses_no_private_tool_or_retriever(self) -> None:
        report, plans = self.review("P09", TEAM)
        self.assertFalse(plans[0].tools)
        self.nearest.assert_not_called()
        self.verified.assert_not_called()
        self.assertEqual(report["verdict"], "REVIEW")
        report, plans = self.review("P01", TEAM)
        self.assertEqual(len(plans), 1)
        self.assertEqual(self.nearest.call_args.args[0].facts, (ADR,))
        self.assertNotIn("capture_cycle", report)
        self.paths.assert_not_called()

    def test_unverified_patch_and_task_do_not_steer_the_search(self) -> None:
        request = build("P01")
        with self.assertRaises(InvalidInput):
            self.runner.parse({**request, "head_sha": "0" * 64}, "FULL")
        self.connect.assert_not_called()
        parsed = self.runner.parse({**request, "task": "CONTROL_MARKER"}, "FULL")
        search = self.runner.retrieve(parsed, None)
        self.assertNotIn("CONTROL_MARKER", search.query)
        self.assertNotIn("diff", parsed.fields)
        self.assertNotIn("task", parsed.fields)
        with self.assertRaises(Unavailable):
            self.runner.retrieve(parsed, "CONTROL_MARKER")
        with self.assertRaises(Unavailable):
            self.runner.plan(parsed, search, ["unknown"], None)

    def test_changed_projection_discards_retry_or_final_result(self) -> None:
        parsed = self.runner.parse(build("P01"), "FULL")
        search = self.runner.retrieve(parsed, None)
        plan = self.runner.plan(parsed, search, [], None)
        result = self.runner.call(parsed, search, plan)
        for changed in (
            replace(FULL, epoch=2),
            replace(FULL, id="new"),
            replace(FULL, facts=(ADR,)),
        ):
            self.load.return_value = changed
            with self.assertRaisesRegex(Unavailable, "STALE_PROJECTION"):
                self.runner.retrieve(parsed, "WRITES")
            with self.assertRaisesRegex(Unavailable, "STALE_PROJECTION"):
                self.runner.decide(parsed, search, [], result)

    def test_cross_scope_search_and_tool_results_are_rejected(self) -> None:
        self.load.return_value = TEAM
        parsed = self.runner.parse(build("P01"), "TEAM")
        search = self.runner.retrieve(parsed, None)
        plan = self.runner.plan(parsed, search, [], None)
        with self.assertRaises(Unavailable):
            self.runner.call(parsed, replace(search, view=FULL), plan)
        self.verified.assert_not_called()
        with self.assertRaises(Unavailable):
            self.runner.decide(parsed, search, [], tools.Result(FULL))
        with self.assertRaises(Unavailable):
            self.runner.retrieve(parsed, "WRITES")

    def test_graph_outage_is_distinct_from_missing_evidence(self) -> None:
        self.verified.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.review("P03")
        self.paths.assert_not_called()
