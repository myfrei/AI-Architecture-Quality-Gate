"""Exercise the compiled LangGraph, including conditional hops and lease rechecks."""

import json
import unittest
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from unittest.mock import Mock, call, patch
from uuid import uuid4

from examples.quiz.request import build
from tests.api.test_reports import MANIFEST, _raw

from archguard.agent.contracts import Job
from archguard.ingest.config import SOURCES
from archguard.policy.engine import verify_request
from archguard.retrieval.models import Projection, Unavailable

try:
    from archguard.agent.flow import Agent
    from archguard.agent.tools import Parsed, Plan, Result, Search, Tool, Tools
except ModuleNotFoundError as exc:
    if exc.name not in {"langgraph", "psycopg", "numpy", "onnxruntime", "tokenizers"}:
        raise
    raise unittest.SkipTest("Requires the agent image") from exc

DRAFT = json.dumps(
    {
        "explanation": [
            {"code": "CAPTURE_OUTSIDE_ALLOWLIST", "facts": ["f1", "f2"]},
            {"code": "POSSIBLE_FEEDBACK", "facts": ["f1", "f3", "f4"]},
        ]
    }
)


class FlowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.job = Job(
            uuid4(),
            1,
            uuid4(),
            uuid4(),
            "FULL",
            1,
            uuid4(),
            "a" * 64,
            build("P01"),
            uuid4(),
            "b" * 64,
            "quiz",
            MANIFEST.version,
        )
        self.model = Mock(return_value=DRAFT)
        self.check = Mock()
        self.tools = Mock(spec=Tools)
        self.tools.reviewer.manifest = MANIFEST
        self.tools.reviewer.rule_hash = self.job.rule_hash
        self.agent = Agent(self.tools, self.model)
        self.configure(self.job, "P01", ("CDC",))

    @contextmanager
    def trace(self) -> Iterator[list[tuple[str, Mock]]]:
        spans: list[tuple[str, Mock]] = []

        @contextmanager
        def capture(name: str) -> Iterator[Mock]:
            span = Mock()
            spans.append((name, span))
            yield span

        with patch("archguard.agent.flow.telemetry.step", capture):
            yield spans

    def configure(self, job: Job, case: str, tools: tuple[Tool, ...]) -> None:
        view = Projection(
            job.scope,
            str(job.scope_id),
            str(job.projection_id),
            "r1",
            1,
            (),
            "quiz",
            "quiz_" + job.scope.lower() + "_v1",
            frozenset(
                k for k, (label, _) in SOURCES.items() if job.scope == "FULL" or label == "TEAM"
            ),
        )
        fields, changes = verify_request(MANIFEST, job.body)
        self.tools.parse.return_value = Parsed(
            job.scope,
            {k: fields[k] for k in ("project_id", "base_sha", "head_sha")},
            changes,
            (),
            view,
            {},
        )
        self.tools.retrieve.return_value = Search(view, "", {}, None)
        self.tools.rerank.return_value = []
        self.tools.plan.return_value = Plan(tools, None)
        self.tools.call.return_value = Result(view)
        self.tools.verify.side_effect = (
            ["WRITES", None] if case == "P01" and job.scope == "FULL" else [None]
        )
        self.tools.decide.return_value = _raw(case, job.scope)

    def test_two_rounds_and_reusable_graph_with_no_shared_context(self) -> None:
        with self.trace() as spans:
            first = self.agent.review(self.job, self.check)
        self.assertEqual(
            [name for name, _ in spans],
            ["authorize", "parse"]
            + ["retrieve", "rerank", "plan", "graph", "verify"] * 2
            + ["decide", "generate", "guard"],
        )
        self.assertEqual(
            [(name, c) for name, span in spans for c in span.outcome.call_args_list],
            [("verify", call("retry"))],
        )
        self.assertEqual(first.public["explanation_mode"], "MODEL")
        self.assertEqual(
            [s.name for s in first.steps],
            ["authorize", "parse"]
            + ["retrieve", "rerank", "plan", "call", "verify"] * 2
            + ["decide", "explain", "guard"],
        )
        self.assertEqual([c.args[1] for c in self.tools.retrieve.call_args_list], [None, "WRITES"])
        self.model.assert_called_once()
        self.assertLessEqual(self.model.call_args.args[1], 30)
        other = replace(self.job, id=uuid4(), scope="TEAM", scope_id=uuid4(), projection_id=uuid4())
        self.configure(other, "P01", ("CDC",))
        # Deliberately replay the closed draft to the restricted review.
        with self.trace() as spans:
            second = self.agent.review(other, self.check)
        dict(spans)["guard"].outcome.assert_called_once_with("fallback")
        self.assertEqual(second.public["explanation_mode"], "TEMPLATE")
        self.assertEqual(sum(s.name == "retrieve" for s in second.steps), 1)
        self.assertNotIn("POSSIBLE_FEEDBACK", self.model.call_args.args[0].user)
        self.assertNotIn("path", json.dumps(second.public))
        self.assertEqual(second.public["review_id"], str(other.id))

    def test_no_allowed_tool_goes_straight_to_verification(self) -> None:
        job = replace(self.job, scope="TEAM", body=build("P09"))
        self.configure(job, "P09", ())
        with self.trace() as spans:
            out = self.agent.review(job, self.check)
        self.assertNotIn("graph", dict(spans))
        self.assertNotIn("generate", dict(spans))
        dict(spans)["guard"].outcome.assert_not_called()
        self.assertEqual(out.public["verdict"], "REVIEW")
        self.assertNotIn("call", [s.name for s in out.steps])
        self.tools.call.assert_not_called()
        self.model.assert_not_called()

    def test_sql_pass_needs_no_model(self) -> None:
        job = replace(self.job, body=build("P07"))
        self.configure(job, "P07", ("OWNERSHIP",))
        out = self.agent.review(job, self.check)
        self.assertEqual(out.public["verdict"], "PASS")
        self.assertEqual(sum(s.name == "call" for s in out.steps), 1)
        self.model.assert_not_called()

    def test_template_profile_has_no_generation_or_model_failure(self) -> None:
        with self.trace() as spans:
            out = Agent(self.tools).review(self.job, self.check)
        self.assertEqual(out.public["explanation_mode"], "TEMPLATE")
        self.assertNotIn("generate", dict(spans))
        dict(spans)["guard"].outcome.assert_not_called()

    def test_no_new_fact_stops_after_two_attempts_without_pass(self) -> None:
        self.tools.verify.side_effect = ["WRITES", "WRITES"]
        self.tools.decide.return_value = _raw("P03")
        out = self.agent.review(self.job, self.check)
        self.assertEqual(out.public["verdict"], "REVIEW")
        self.assertEqual(self.tools.retrieve.call_count, 2)
        self.model.assert_not_called()

    def test_unavailable_first_tool_has_no_verdict_of_pass(self) -> None:
        self.tools.call.side_effect = TimeoutError("private query")
        with self.trace() as spans:
            out = self.agent.review(self.job, self.check)
        dict(spans)["graph"].outcome.assert_called_once_with("fallback")
        self.assertNotIn("generate", dict(spans))
        self.assertEqual(out.public["verdict"], "REVIEW")
        self.assertEqual(out.public["findings"][0]["sources"], [])
        self.tools.decide.assert_not_called()
        self.model.assert_not_called()

    def test_second_lookup_timeout_preserves_first_round_violation(self) -> None:
        self.tools.retrieve.side_effect = [self.tools.retrieve.return_value, TimeoutError]
        partial = _raw("P01")
        partial["capture_cycle"] = "UNKNOWN"
        finding = partial["findings"][0]
        del finding["path"], finding["edges"]
        finding["sources"] = partial["evidence"] = finding["sources"][:1]
        finding["reason"] = "Таблица вне разрешённого списка."
        self.tools.decide.return_value = partial
        with self.trace() as spans:
            out = self.agent.review(self.job, self.check)
        dict(spans)["retrieve"].outcome.assert_called_once_with("fallback")
        self.assertNotIn("generate", dict(spans))
        self.assertEqual(out.public["verdict"], "BLOCK")
        self.assertNotIn("path", out.public["findings"][0])
        self.model.assert_not_called()

    def test_unauthorized_before_generation_and_on_return(self) -> None:
        for index in (7, 8):
            with self.subTest(index=index):
                self.configure(self.job, "P01", ("CDC",))
                self.model.reset_mock()
                self.check.side_effect = [None] * (index - 1) + [Unavailable("STALE_PROJECTION")]
                with self.trace() as spans:
                    with self.assertRaisesRegex(Unavailable, "STALE_PROJECTION"):
                        self.agent.review(self.job, self.check)
                self.assertEqual(self.model.call_count, index - 7)
                self.assertEqual(sum(name == "generate" for name, _ in spans), index - 7)

    def test_wrong_rule_version_or_expired_budget_aborts(self) -> None:
        with self.assertRaisesRegex(Unavailable, "STALE_PROJECTION"):
            self.agent.review(replace(self.job, rule_hash="c" * 64), self.check)
        with patch("archguard.agent.flow.JOB_SECONDS", 0), self.assertRaises(TimeoutError):
            self.agent.review(self.job, self.check)
        self.tools.parse.assert_not_called()

    def test_timed_out_model_preserves_review(self) -> None:
        self.model.side_effect = TimeoutError
        with self.trace() as spans:
            out = self.agent.review(self.job, self.check)
        dict(spans)["generate"].outcome.assert_called_once_with("fallback")
        dict(spans)["guard"].outcome.assert_called_once_with("fallback")
        self.assertEqual(out.public["explanation_mode"], "TEMPLATE")
        self.assertEqual(out.public["verdict"], "BLOCK")
        self.assertEqual(out.public["capture_cycle"], "PRESENT")
        self.model.assert_called_once()
