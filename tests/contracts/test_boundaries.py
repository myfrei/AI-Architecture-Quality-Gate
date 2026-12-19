"""Pin public behaviour across a private publication, a role change and backend outages."""

import json
import unittest
from dataclasses import asdict, replace
from unittest.mock import MagicMock, Mock, patch
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from examples.quiz.request import build

from archguard.agent.contracts import Job
from archguard.ingest.batch import projection_manifest
from archguard.ingest.config import SOURCES
from archguard.retrieval.models import Fact, Projection

try:
    from tests.agent.test_tools import ADR, SUB, WRITE
    from tests.ingest.test_batch import RULE
    from tests.projects.fixtures import demo

    from archguard.agent import tools
    from archguard.agent.flow import Agent
    from archguard.api import reviews, worker
    from archguard.api.access import Principal
    from archguard.retrieval import graph, store
    from archguard.retrieval.reviewer import Reviewer
except ModuleNotFoundError as exc:
    if exc.name not in {"langgraph", "psycopg", "numpy", "onnxruntime", "tokenizers"}:
        raise
    raise unittest.SkipTest("Requires the agent image") from exc


def _projection(scope: str, *facts: Fact) -> Projection:
    """Derive the visible revision before assigning test-local proof IDs."""
    docs: dict[str, list[Fact]] = {}
    for fact in facts:
        docs.setdefault(fact.document, []).append(fact)
    revision, visible = projection_manifest(
        {"documents": {k: [asdict(f) for f in rows] for k, rows in docs.items()}, "policy": RULE},
        scope,
        demo(),
    )
    pid = uuid5(NAMESPACE_URL, revision)
    rows = tuple(
        replace(
            f,
            id=str(uuid5(pid, f"fact/{doc}/{i}")),
            chunk_id=str(uuid5(pid, f"chunk/{doc}/{i}")),
        )
        for doc in visible
        for i, f in enumerate(docs[doc])
    )
    return Projection(
        scope,
        str(uuid5(NAMESPACE_URL, scope)),
        str(pid),
        revision,
        1,
        rows,
        "quiz",
        "quiz_" + scope.lower() + "_v1",
        frozenset(k for k, (label, _) in SOURCES.items() if scope == "FULL" or label == "TEAM"),
    )


class ReviewBoundaries(unittest.TestCase):
    def setUp(self) -> None:
        self.reviewer = Reviewer(demo())
        rank = Mock(side_effect=lambda _, rows: list(rows))
        self.reviewer.__dict__.update(encoder=Mock(), reranker=Mock(rank=rank))
        self.model = Mock(return_value=None)
        self.agent = Agent(tools.Tools(self.reviewer), self.model)
        self.load = self.enterContext(patch.object(tools, "_load"))
        self.enterContext(
            patch.object(
                store, "nearest", side_effect=lambda v, _: {r.chunk_id: r.text for r in v.facts}
            )
        )
        self.graph = self.enterContext(patch.object(graph, "verified", side_effect=lambda v: v))
        # Supply the fixture's single subscription and write. graph.routes still
        # validates the ordered pair before the decision engine checks the target.
        self.paths = self.enterContext(patch.object(graph, "_read", side_effect=self.route))

    @staticmethod
    def route(query: str, view: Projection, topics: list[str]) -> list[list[str]]:
        if SUB.subject not in topics:
            return []
        return [[view.document("connector-table")[0].id, view.document("delivery-flow")[0].id]]

    def job(self, view: Projection, case: str = "P01") -> Job:
        self.load.return_value = view
        self.visible = reviews.Version(
            uuid4(),
            UUID(view.id),
            view.revision,
            {f.chunk_id: {**f.reference(), "crop_hash": "0" * 64} for f in view.facts},
        )
        return Job(
            uuid4(),
            1,
            uuid5(NAMESPACE_URL, "user/" + view.scope),
            UUID(view.scope_id),
            view.scope,
            view.epoch,
            UUID(view.id),
            self.visible.approval_hash,
            build(case),
            self.visible.snapshot,
            self.reviewer.rule_hash,
            "quiz",
            self.reviewer.manifest.version,
        )

    def test_private_write_changes_full_diagnosis_only(self) -> None:
        teams = []
        cycles = []
        for edge in (
            WRITE,
            replace(WRITE, object="audit.record", text="worker WRITES audit.record", revision=2),
        ):
            full = self.agent.review(self.job(_projection("FULL", ADR, SUB, edge)), lambda: None)
            cycles.append(full.public["capture_cycle"])
            job = self.job(_projection("TEAM", ADR, SUB, edge))
            team = self.agent.review(job, lambda: None)
            self.assertEqual(team.public["explanation_mode"], "TEMPLATE")
            self.assertEqual(team.public["verdict"], "BLOCK")
            self.assertEqual([r["document"] for r in team.raw["evidence"]], ["adr-cdc"])
            self.assertNotIn("capture_cycle", team.public)
            self.assertNotIn("path", team.public["findings"][0])
            self.assertEqual(self.model.call_count, 2)
            prompt = self.model.call_args.args[0]
            teams.append(
                (team.raw, {k: v for k, v in team.public.items() if k != "review_id"}, prompt)
            )
            self.model.reset_mock()
        self.assertEqual(cycles, ["PRESENT", "ABSENT"])
        self.assertEqual(teams[0], teams[1])

    def test_role_change_during_generation_cancels_the_write(self) -> None:
        job = self.job(_projection("FULL", ADR, SUB, WRITE))
        actor = Principal(
            "quiz", job.subject_id, job.scope_id, "FULL", job.epoch, frozenset({"review"})
        )
        db = MagicMock()
        db.execute.return_value.fetchone.return_value = (1,)
        db.execute.return_value.rowcount = 1
        with (
            patch.object(worker, "current", return_value=actor) as current,
            patch.object(worker, "version", return_value=self.visible),
            patch.object(worker, "_save") as save,
        ):

            def downgrade(*_: object) -> None:
                current.return_value = replace(
                    actor, scope="TEAM", scope_id=uuid4(), epoch=actor.epoch + 1
                )

            self.model.side_effect = downgrade
            self.assertEqual(worker._execute(db, self.agent, job), "stale")
            self.model.assert_called_once()
            save.assert_not_called()
        actions = [
            c.args[1][-1]
            for c in db.execute.call_args_list
            if "INSERT INTO audit_event" in c.args[0]
        ]
        self.assertEqual(actions, ["review.stale"])

    def test_model_and_graph_outages_have_distinct_outcomes(self) -> None:
        full = _projection("FULL", ADR, SUB, WRITE)
        self.model.side_effect = TimeoutError
        blocked = self.agent.review(self.job(full), lambda: None)
        self.assertEqual(blocked.public["verdict"], "BLOCK")
        self.assertEqual(blocked.public["explanation_mode"], "TEMPLATE")
        self.assertEqual(blocked.public["capture_cycle"], "PRESENT")
        self.assertEqual(len(blocked.public["findings"][0]["sources"]), 3)
        self.model.assert_called_once()
        self.model.reset_mock()
        permitted = self.agent.review(self.job(full, "P03"), lambda: None)
        self.assertEqual(permitted.public["verdict"], "PASS")
        self.graph.side_effect = TimeoutError
        degraded = self.agent.review(self.job(full, "P03"), lambda: None)
        self.assertEqual(degraded.public["verdict"], "REVIEW")
        self.assertEqual(degraded.public["findings"][0]["sources"], [])
        self.assertNotIn("path", degraded.public["findings"][0])
        self.assertNotIn("capture_cycle", degraded.public)
        self.model.assert_not_called()

    def test_second_graph_read_outage_preserves_only_the_proven_block(self) -> None:
        self.paths.side_effect = TimeoutError
        result = self.agent.review(self.job(_projection("FULL", ADR, SUB, WRITE)), lambda: None)
        self.assertEqual(result.public["capture_cycle"], "UNKNOWN")
        self.assertEqual(result.public["verdict"], "BLOCK")
        self.assertFalse(any("path" in f for f in result.public["findings"]))
        self.assertEqual([r["document"] for r in result.raw["evidence"]], ["adr-cdc"])
        self.model.assert_not_called()

    def test_pdf_footer_stays_out_of_prompt_render_audit_and_telemetry(self) -> None:
        import io

        try:
            import pdfplumber
            from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
            from prometheus_client import generate_latest
            from tests.ingest.test_extract import ownership_pdf

            from archguard import telemetry
            from archguard._monitor import Monitor
            from archguard.agent import explanation, flow
            from archguard.ingest.extract import extract
        except ModuleNotFoundError as exc:
            if (exc.name or "").partition(".")[0] not in {
                "pdfplumber",
                "opentelemetry",
                "prometheus_client",
            }:
                raise
            self.skipTest("Requires document extraction and telemetry packages")

        marker = "ArchiveNote7842"
        document = ownership_pdf(marker)
        with pdfplumber.open(io.BytesIO(document)) as pdf:
            self.assertIn(marker, pdf.pages[0].extract_text())
        rows = [r["fact"] for r in extract("ownership", document)["candidates"]]
        self.assertEqual(len(rows), 4)
        self.assertNotIn(marker, json.dumps(rows))
        owners = [
            Fact(
                str(i),
                str(i),
                "registry",
                "ownership",
                1,
                r["page"],
                tuple(r["bbox"]),
                r["text"],
                r["subject"],
                r["predicate"],
                r["object"],
                None,
                len(rows),
                False,
            )
            for i, r in enumerate(rows)
        ]
        job = self.job(_projection("TEAM", *owners), "P05")
        self.model.return_value = json.dumps(
            {"explanation": [{"code": "CROSS_SERVICE_WRITE", "facts": ["f1", "f2"]}]}
        )
        db = MagicMock()
        db.execute.return_value.fetchone.return_value = (1,)
        db.execute.return_value.rowcount = 1
        actor = Principal(
            "quiz", job.subject_id, job.scope_id, job.scope, job.epoch, frozenset({"review"})
        )
        exporter = InMemorySpanExporter()
        monitor = Monitor("worker", exporter)
        self.addCleanup(monitor.provider.shutdown)
        with (
            patch.object(telemetry, "_monitor", monitor),
            patch.object(worker, "current", return_value=actor),
            patch.object(worker, "version", return_value=self.visible),
            patch.object(flow, "render", wraps=explanation.render) as render,
            telemetry.execution(None, 1, 0) as interval,
        ):
            status = worker._execute(db, self.agent, job)
            interval.outcome(status)
        self.assertEqual(status, "done")
        self.model.assert_called_once()
        render.assert_called_once()
        self.assertNotIn(marker, str(self.model.call_args.args[0]))
        self.assertNotIn(marker, json.dumps(render.call_args.args))
        writes = [c.args for c in db.execute.call_args_list]
        audit = [params for sql, params in writes if "INSERT INTO audit_event" in sql]
        self.assertEqual(audit, [(job.project_id, job.id, job.subject_id, "review.done")])
        (report,) = [params[1].obj for sql, params in writes if "INSERT INTO review_output" in sql]
        self.assertEqual(
            (report["scope"], report["verdict"], report["explanation_mode"]),
            ("TEAM", "BLOCK", "MODEL"),
        )
        self.assertNotIn(marker, json.dumps(report))
        monitor.provider.force_flush()
        spans = exporter.get_finished_spans()
        self.assertIn("generate", {s.name for s in spans})
        self.assertNotIn(marker, "".join(s.to_json() for s in spans))
        self.assertNotIn(marker.encode(), generate_latest(monitor.registry))
