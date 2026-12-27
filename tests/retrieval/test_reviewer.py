import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from examples.quiz.request import build
from infra.projects import request
from tests.projects.fixtures import demo

from archguard.policy import InvalidInput
from archguard.projects.package import load
from archguard.retrieval.models import Fact, Projection, Unavailable

try:
    from archguard.retrieval import graph, reviewer, store
except ModuleNotFoundError as exc:
    if exc.name not in {"psycopg", "numpy", "onnxruntime", "tokenizers"}:
        raise
    raise unittest.SkipTest("Requires reviewer dependencies") from exc


class ReviewerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.worker = reviewer.Reviewer(demo())
        self.connect = self.enterContext(patch.object(reviewer, "connect"))
        self.load = self.enterContext(patch.object(store, "load"))
        self.original = Projection(
            "TEAM",
            "scope",
            "id",
            "revision",
            1,
            (),
            "quiz",
            "quiz_team_v1",
            frozenset({"adr-cdc", "ownership"}),
        )
        self.load.return_value = self.original
        self.enterContext(patch.object(graph, "verified", side_effect=lambda view: view))
        self.search = self.enterContext(patch.object(store, "nearest", return_value={}))
        self.worker.__dict__.update(encoder=Mock(), reranker=Mock(rank=Mock(return_value=[])))

    def test_patch_cannot_choose_scope_or_bypass_sha_verification(self) -> None:
        for extra in ({"scope": "FULL"}, {"head_sha": "0" * 64}, {"project_id": "other"}):
            with self.subTest(extra=extra), self.assertRaises(InvalidInput):
                self.worker.review({**build("P01"), **extra}, scope="TEAM")
        self.connect.assert_not_called()

    def test_operator_references_use_registered_document_keys(self) -> None:
        project, _ = load(Path(__file__).resolve().parents[2] / "examples/orders")
        worker = reviewer.Reviewer(project)
        worker.__dict__.update(encoder=Mock(), reranker=Mock(rank=Mock(return_value=["extra"])))
        path = next(iter(project.files))
        patch_body = request(project, path, "UPDATE billing.invoice SET quantity = 2", "Счёт")
        facts = tuple(
            Fact(
                key,
                key,
                "file",
                "ownership",
                1,
                1,
                (0.0, 0.0, 1.0, 1.0),
                table,
                owner,
                "OWNS",
                table,
                None,
                2,
                False,
            )
            for key, table, owner in (
                ("main", "billing.invoice", "billing"),
                ("extra", "checkout.orders", "checkout"),
            )
        )
        self.load.return_value = replace(
            self.original,
            project_id=project.project_id,
            facts=facts,
            visible_roles=frozenset({"ownership"}),
        )
        result = worker.review(patch_body, scope="TEAM")
        self.assertEqual(result["verdict"], "BLOCK")
        for refs in (result["findings"][0]["sources"], result["evidence"], result["context"]):
            self.assertEqual([ref["document"] for ref in refs], ["owners"])

        updated = "UPDATE billing.invoice SET quantity = 2 WHERE id = 31"
        before = worker.review(request(project, path, updated, "Счёт"), scope="TEAM")
        self.assertEqual(before["verdict"], "REVIEW")
        # A published v1 package keeps its grammar. Opt-in changes the manifest.
        version = project.version
        project.files[path]["parser"] = "sql.update.v2"
        project.config["rules"][0]["type"] = "ownership.write.v2"
        project.validate()
        self.assertNotEqual(project.version, version)
        newer = reviewer.Reviewer(project)
        newer.__dict__.update(encoder=Mock(), reranker=Mock(rank=Mock(return_value=[])))
        after = newer.review(request(project, path, updated, "Счёт"), scope="TEAM")
        self.assertEqual(after["verdict"], "BLOCK")
        self.assertEqual(after["findings"][0]["rule"], "DB-01")
        self.assertEqual(after["findings"][0]["sources"][0]["document"], "owners")

    def test_changed_projection_or_epoch_discards_result(self) -> None:
        for change in (replace(self.original, epoch=2), replace(self.original, id="new")):
            self.load.side_effect = [self.original, change]
            with self.assertRaisesRegex(Unavailable, "STALE_PROJECTION"):
                self.worker.review(build("P01"), scope="TEAM")

    def test_neutral_socket_result_does_not_need_vector_search(self) -> None:
        result = self.worker.review(build("P09"), scope="TEAM")
        self.search.assert_not_called()
        self.assertEqual(result["context"], [])
        self.assertEqual(result["verdict"], "REVIEW")
        self.assertEqual(self.load.call_count, 2)
