import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from examples.request import build

from archguard.policy import InvalidInput
from archguard.retrieval.models import Projection, Unavailable

try:
    from archguard.retrieval import graph, reviewer, store
except ModuleNotFoundError as exc:
    if exc.name not in {"psycopg", "numpy", "onnxruntime", "tokenizers"}:
        raise
    raise unittest.SkipTest("Requires reviewer dependencies") from exc


class ReviewerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.worker = reviewer.Reviewer(Path(__file__).resolve().parents[2] / "examples")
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
