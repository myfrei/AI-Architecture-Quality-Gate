import hashlib
import unittest
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from tests.projects.fixtures import demo

from archguard.ingest.config import MODEL_VERSION
from archguard.retrieval.models import Fact, Projection, Unavailable

try:
    from archguard.retrieval import store
except ModuleNotFoundError as exc:
    if exc.name != "psycopg":
        raise
    raise unittest.SkipTest("Requires psycopg") from exc


class PackageBindingTests(unittest.TestCase):
    def test_cli_rejects_stale_binding_even_with_same_base(self) -> None:
        saved = demo()
        current = replace(saved, config=deepcopy(saved.config))
        db = Mock()
        db.execute.return_value.fetchone.return_value = (
            "scope",
            "projection",
            "rev",
            1,
            MODEL_VERSION,
            "quiz_team_v1",
            "snapshot",
        )
        db.execute.return_value.fetchall.return_value = []
        with patch.object(store, "read", return_value=current):
            current.sources["sockets"]["title"] = "Новый закрытый заголовок"
            store.load(db, "TEAM", "quiz", expected=saved)
            sql = next(item for item in current.files.values() if item["parser"] == "sql.update.v1")
            sql["service"] = "other"
            current.validate()
            self.assertEqual(current.base_sha, saved.base_sha)
            with self.assertRaisesRegex(Unavailable, "STALE_PROJECTION"):
                store.load(db, "TEAM", "quiz", expected=saved)


class ScopedSearchTests(unittest.TestCase):
    def setUp(self) -> None:
        fact = Fact(
            "proof",
            "chunk",
            "doc",
            "adr-cdc",
            1,
            1,
            (0, 0, 1, 1),
            "Правило",
            "CDC-01",
            "APPLIES_TO",
            "status",
            "notification.outbox",
            1,
            False,
        )
        self.view = Projection(
            "TEAM",
            "scope",
            "projection",
            "rev",
            1,
            (fact,),
            "quiz",
            "quiz_team_v1",
            frozenset({"adr-cdc", "ownership"}),
        )
        self.filters = {
            "project_id": "quiz",
            "scope_id": "scope",
            "projection_id": "projection",
            "model_version": MODEL_VERSION,
        }
        self.payload = {
            **self.filters,
            "document_id": "doc",
            "chunk_id": "chunk",
            "assertion_id": "proof",
            "text_hash": hashlib.sha256(fact.text.encode()).hexdigest(),
        }
        self.enterContext(patch.object(Path, "read_text", return_value="a" * 64))
        self.search = self.enterContext(patch.object(store, "_request"))
        self.hit = {"id": "chunk", "payload": self.payload}
        self.search.return_value = {"status": "ok", "result": {"points": [self.hit]}}

    def test_queryset_scope_is_applied_before_top_k(self) -> None:
        self.assertEqual(store.nearest(self.view, [0.0] * 384), {"chunk": "Правило"})
        args = self.search.call_args.args
        self.assertEqual(args[3], "/collections/quiz_team_v1/points/query")
        limit = args[4]["limit"]
        must = args[4]["filter"]["must"]
        self.assertEqual(limit, 12)
        self.assertIn({"has_id": ["chunk"]}, must)
        for key, value in self.filters.items():
            self.assertIn({"key": key, "match": {"value": value}}, must)

    def test_closed_stale_or_unconfirmed_candidates_do_not_reach_rerank(self) -> None:
        for name in self.payload:
            with self.subTest(field=name), self.assertRaises(Unavailable):
                self.hit["payload"] = {**self.payload, name: "tampered"}
                store.nearest(self.view, [0.0] * 384)
        self.hit["payload"] = self.payload
        self.hit["id"] = "closed"
        with self.assertRaises(Unavailable):
            store.nearest(self.view, [0.0] * 384)

    def test_missing_projection_does_not_use_another_scope(self) -> None:
        db = Mock()
        db.execute.return_value.fetchone.return_value = None
        with self.assertRaisesRegex(Unavailable, "NO_COMPATIBLE_PROJECTION"):
            store.load(db, "TEAM", "quiz")
        db.execute.assert_called_once()
        with self.assertRaisesRegex(Unavailable, "INVALID_SCOPE"):
            store.load(db, "ROOT", "quiz")
        db.execute.assert_called_once()

    def test_no_query_for_empty_scope(self) -> None:
        view = Projection(
            "TEAM",
            "scope",
            "projection",
            "rev",
            1,
            (),
            "quiz",
            "quiz_team_v1",
            frozenset({"adr-cdc", "ownership"}),
        )
        self.assertEqual(store.nearest(view, [0.0] * 384), {})
        self.search.assert_not_called()
