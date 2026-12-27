import os
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from uuid import uuid4

from archguard.ingest import indexes, storage
from archguard.ingest.batch import Rejected, store
from archguard.ingest.storage import Index, _purge, _sweep, collect


class StorageTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = Mock()
        self.db.execute.return_value.fetchone.return_value = (True,)
        self.idx = Index(uuid4(), uuid4(), "test_team", False)

    def test_only_old_unreferenced_single_link_objects_are_removed(self) -> None:
        old, linked, pinned, recent = [
            self.root / store(raw, self.root) for raw in (b"old", b"linked", b"root", b"new")
        ]
        for path in (old, linked, pinned):
            os.utime(path, (1, 1))
        os.link(linked, self.root / "other")
        (self.root / ("a" * 64)).symlink_to(pinned)
        (self.root / ("b" * 64)).mkdir()
        self.db.execute.return_value.fetchone.return_value = (int(time.time()) - 86400,)
        self.db.execute.return_value.fetchall.return_value = [(pinned.name,)]
        plan = _sweep(self.db, None, 1, "plan", self.root)
        self.assertEqual((plan["objects"], plan["object_bytes"], plan["applied"]), (1, 3, False))
        self.assertTrue(old.is_file())
        self.db.execute.return_value.fetchall.return_value = [(pinned.name,), (old.name,)]
        with self.assertRaisesRegex(Rejected, "PLAN_CHANGED"):
            _sweep(self.db, None, 1, plan["plan_sha256"], self.root)
        self.assertTrue(old.is_file())
        self.db.execute.return_value.fetchall.return_value = [(pinned.name,)]
        result = _sweep(self.db, None, 1, plan["plan_sha256"], self.root)
        self.assertTrue(result["applied"])
        self.assertFalse(old.exists())
        self.assertTrue(all(path.is_file() for path in (linked, recent, pinned)))
        self.assertTrue((self.root / ("a" * 64)).is_symlink())

    def test_neither_pending_publication_nor_concurrent_writer_allows_cleanup(self) -> None:
        for project in ("demo", None):
            self.db.execute.return_value.fetchone.return_value = (False,)
            with self.assertRaisesRegex(Rejected, "STORAGE_BUSY"):
                _sweep(self.db, project, 1, "plan", self.root)
        self.db.execute.return_value.fetchone.return_value = (True,)
        with self.assertRaisesRegex(Rejected, "BUILDING"):
            _sweep(self.db, "demo", 1, "plan", self.root)

    def test_receipt_is_bound_to_retention_project_and_exact_set(self) -> None:
        with (
            patch.object(storage, "_indexes", return_value=[self.idx]) as candidates,
            patch.object(storage, "_purge") as purge,
        ):
            plan = _sweep(self.db, "demo", 1, "plan", self.root)
            receipt = plan["plan_sha256"]
            self.assertEqual(plan["retired"], 1)
            for project, days in [("demo", 2), ("second", 1)]:
                with self.assertRaisesRegex(Rejected, "PLAN_CHANGED"):
                    _sweep(self.db, project, days, receipt, self.root)
            candidates.return_value = [self.idx._replace(staged=True)]
            with self.assertRaisesRegex(Rejected, "PLAN_CHANGED"):
                _sweep(self.db, "demo", 1, receipt, self.root)
            purge.assert_not_called()
            candidates.return_value = [self.idx]
            _sweep(self.db, "demo", 1, receipt, self.root)
            purge.assert_called_once_with(self.db, "demo", self.idx)

    def test_partial_cleanup_leaves_recoverable_marker(self) -> None:
        with patch.object(storage, "purge_indexes", side_effect=RuntimeError("busy")):
            with self.assertRaises(RuntimeError):
                _purge(self.db, "demo", self.idx)
            self.db.execute.assert_called_once()
            self.assertIn("PURGING", self.db.execute.call_args.args[0])
            self.db.reset_mock()
            with self.assertRaises(RuntimeError):
                _purge(self.db, "demo", self.idx._replace(staged=True))
            self.db.execute.assert_not_called()
        with patch.object(storage, "purge_indexes"):
            _purge(self.db, "demo", self.idx)
            self.assertIn("COLD", self.db.execute.call_args.args[0])

    def test_invalid_cli_rejected_before_connection(self) -> None:
        with patch.object(storage, "connect") as connect:
            for project, days, confirm in [
                ("", 1, "plan"),
                (None, 0, "plan"),
                ("quiz", 1, "yes"),
                (None, 3651, "plan"),
            ]:
                with self.assertRaises(Rejected):
                    collect(project, days, confirm)
            connect.assert_not_called()

    def test_delete_uses_both_endpoints_and_verifies_both_stores(self) -> None:
        scope, pid, name, _ = self.idx
        with (
            patch.object(indexes, "_admin_key", return_value="vector"),
            patch.object(indexes, "graph_auth", return_value="graph"),
            patch.object(indexes, "_cypher") as cypher,
            patch.object(indexes, "_graph") as graph,
            patch.object(indexes, "_vectors") as vectors,
            patch.object(
                indexes,
                "_request",
                return_value={"status": "ok", "result": {"status": "completed"}},
            ) as request,
        ):
            indexes.purge_indexes("demo", name, scope, pid)
            statements = cypher.call_args.args[1]
            self.assertEqual(statements[0]["statement"].count(indexes._KEYS), 3)
            self.assertNotIn("DETACH", str(statements))
            graph.assert_called_once_with(
                {"project_id": "demo", "scope_id": str(scope), "snapshot_id": str(pid)},
                [],
                "graph",
                True,
            )
            self.assertEqual(
                request.call_args.args[3], f"/collections/{name}/points/delete?wait=true"
            )
            clauses = request.call_args.args[4]["filter"]["must"]
            expected = {"project_id": "demo", "scope_id": str(scope), "projection_id": str(pid)}
            self.assertEqual({c["key"]: c["match"]["value"] for c in clauses}, expected)
            vectors.assert_called_once_with(name, expected, [], "vector", True)
            cypher.side_effect = RuntimeError("foreign edge")
            request.reset_mock()
            with self.assertRaises(RuntimeError):
                indexes.purge_indexes("demo", name, scope, pid)
            request.assert_not_called()
