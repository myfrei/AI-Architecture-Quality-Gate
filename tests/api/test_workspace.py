"""Visibility of workspace metadata and public Quiz requests."""

import json
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

from examples.request import build, catalog

from archguard.policy import TrustedManifest

try:
    from archguard.api import workspace
    from archguard.api.access import Fault, Principal
except ModuleNotFoundError as exc:
    if exc.name != "psycopg":
        raise
    raise unittest.SkipTest("Requires API dependencies") from exc


class WorkspaceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.db = Mock()
        self.row = self.db.execute.return_value.fetchone
        self.team = Principal("quiz", uuid4(), uuid4(), "TEAM", 5, frozenset({"review"}))
        self.full = Principal(
            "quiz", uuid4(), uuid4(), "FULL", 1, frozenset({"review", "import", "publish"})
        )

    def test_empty_snapshot_and_published_projection(self) -> None:
        self.row.return_value = (None, None)
        first = workspace.read(self.db, self.full)
        self.assertIsNone(first["revision"])
        self.assertIsNone(first["active_snapshot_id"])
        snapshot = uuid4()
        self.row.return_value = ("full-v1", snapshot)
        published = workspace.read(self.db, self.full)
        self.assertEqual(
            published, {**first, "revision": "full-v1", "active_snapshot_id": str(snapshot)}
        )
        self.assertEqual(self.db.execute.call_args.args[1], (self.full.scope_id,))

    def test_hidden_snapshot_change_cannot_affect_team(self) -> None:
        self.row.side_effect = [("team-v1", uuid4()), ("team-v1", uuid4())]
        first = workspace.read(self.db, self.team)
        self.assertEqual(first, workspace.read(self.db, self.team))
        self.assertNotIn("active_snapshot_id", first)
        self.assertEqual(self.db.execute.call_args.args[1], (self.team.scope_id,))

    def test_regrant_or_subject_switch_invalidates_access_tag(self) -> None:
        self.row.return_value = (None, None)
        initial = workspace.read(self.db, self.team)
        for actor in (replace(self.team, epoch=7), replace(self.team, subject_id=uuid4())):
            changed = workspace.read(self.db, actor)
            self.assertNotEqual(initial["access_tag"], changed["access_tag"])
            self.assertNotIn(str(actor.subject_id), json.dumps(changed))

    def test_publication_requires_full_and_publish(self) -> None:
        self.row.return_value = ("v1", uuid4())
        for actor in (
            replace(self.team, capabilities=self.full.capabilities),
            replace(self.full, capabilities=self.team.capabilities),
        ):
            data = workspace.read(self.db, actor)
            self.assertEqual(data["capabilities"], ["review"])
            self.assertNotIn("active_snapshot_id", data)
        with self.assertRaisesRegex(Fault, "NOT_FOUND"):
            workspace.read(self.db, replace(self.team, capabilities=frozenset()))

    def test_missing_projection_is_not_an_empty_installation(self) -> None:
        for row in (None, (None, uuid4())):
            self.row.return_value = row
            with self.assertRaisesRegex(Fault, "UNAVAILABLE"):
                workspace.read(self.db, self.full)


class ExampleTests(unittest.TestCase):
    def setUp(self) -> None:
        path = Path(__file__).resolve().parents[2] / "examples/quiz.json"
        self.manifest = TrustedManifest.from_dict(json.loads(path.read_text()))

    def test_catalog_contains_only_valid_review_requests(self) -> None:
        entries = workspace.examples(self.manifest, catalog())["examples"]
        self.assertEqual(len({entry["id"] for entry in entries}), 15)
        for entry in entries:
            self.assertEqual(entry, {"id": entry["id"], "request": build(entry["id"])})
            self.assertEqual(
                set(entry["request"]), {"project_id", "task", "diff", "base_sha", "head_sha"}
            )

    def test_unexpected_fields_cannot_escape_in_a_fixture(self) -> None:
        bad = {**catalog(), "P01": {**build("P01"), "verdict": "BLOCK"}}
        for data in (bad, {"P01": build("P01")}, None):
            with self.assertRaisesRegex(Fault, "UNAVAILABLE"):
                workspace.examples(self.manifest, data)
