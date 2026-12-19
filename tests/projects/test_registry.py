import unittest
from dataclasses import asdict
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

from infra import projects

from archguard.projects.package import load

try:
    from archguard.api import access
    from archguard.projects import registry
except ModuleNotFoundError as e:
    if e.name != "psycopg":
        raise
    raise unittest.SkipTest("Requires PostgreSQL client") from e


class Registry(unittest.TestCase):
    def test_project_and_scope_belong_to_request(self) -> None:
        db = Mock()
        subject = uuid4()
        for pid, label in [("orders", "TEAM"), ("internal", "FULL")]:
            db.execute.return_value.fetchall.return_value = [(uuid4(), label, 4, ["review"])]
            principal = access.current(db, subject, pid)
            self.assertEqual((pid, subject), db.execute.call_args.args[1])
            self.assertEqual(principal.project_id, pid)
            self.assertEqual(principal.scope, label)

    def test_no_access_returns_empty_list(self) -> None:
        db = Mock()
        db.execute.return_value.fetchone.return_value = (uuid4(),)
        db.execute.return_value.fetchall.return_value = []
        self.assertEqual(access.projects(db, "digest"), [])

    def test_version_pinning(self) -> None:
        db = Mock()
        p, _ = load(Path(__file__).resolve().parents[2] / "examples/orders")
        db.execute.return_value.fetchone.return_value = (asdict(p), p.version)
        snapshot = uuid4()
        self.assertEqual(registry.read(db, "orders", snapshot=snapshot), p)
        self.assertEqual(db.execute.call_args.args[1], (snapshot, False, "orders"))
        with self.assertRaises(registry.Unregistered):
            registry.read(db, "other")
        db.execute.return_value.fetchone.return_value = (asdict(p), "0" * 64)
        with self.assertRaises(registry.Unregistered):
            registry.read(db, "orders", draft=True)

    def test_grant_rejects_bad_input_before_db(self) -> None:
        with patch.object(projects, "_sql") as sql:
            for pid, subject in [("../", "user"), ("orders", "."), ("orders", "")]:
                with self.assertRaises(ValueError):
                    projects.grant("example", pid, subject, "developer")
            sql.assert_not_called()
