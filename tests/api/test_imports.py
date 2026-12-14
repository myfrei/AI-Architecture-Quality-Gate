import base64
import hashlib
import unittest
from dataclasses import asdict, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import MagicMock, Mock, patch
from uuid import UUID, uuid4

from archguard.ingest.batch import PNG, Rejected, prepare_document, validate
from archguard.ingest.models import Candidate, digest

try:
    from archguard.api import imports
    from archguard.api.access import Fault, Principal
except ModuleNotFoundError as exc:
    if exc.name != "psycopg":
        raise
    raise unittest.SkipTest("The import store requires psycopg") from exc

from tests.projects.fixtures import fixture as package_fixture

BOX = (0.0, 0.0, 1.0, 1.0)
CURATOR = Principal("quiz", uuid4(), uuid4(), "FULL", 1, frozenset({"import", "publish", "review"}))
DEVELOPER = Principal("quiz", uuid4(), uuid4(), "TEAM", 1, frozenset({"review"}))
FACTS = {
    "adr-cdc": Candidate(
        "APPLIES_TO",
        "CDC-01",
        "status",
        1,
        BOX,
        "2. Правило CDC-01",
        qualifier="notification.outbox",
    ),
    "connector-table": Candidate(
        "CONSUMED_BY", "topic", "worker", 2, BOX, "Топик topic", (BOX,) * 4
    ),
    "delivery-flow": Candidate(
        "WRITES", "worker", "db.row", 1, BOX, "worker WRITES db.row", (BOX,) * 2
    ),
    "ownership": Candidate("OWNS", "quiz", "quiz.attempt", 1, BOX, "Владелец quiz", (BOX,) * 4),
    "sockets": Candidate("APPLIES_TO", "WS-01", "gateway", 1, BOX, "1. Правило WS-01"),
}


def fixture(key: str) -> tuple[bytes, dict[str, Any]]:
    raw = PNG + key.encode()
    return raw, {
        "sha256": hashlib.sha256(raw).hexdigest(),
        "warnings": [],
        "candidates": [{"fact": asdict(FACTS[key]), "crop": base64.b64encode(raw).decode()}],
    }


def result(row: object) -> Mock:
    cursor = Mock()
    cursor.fetchone.return_value = row
    return cursor


DEMO = package_fixture({key: fixture(key)[1]["sha256"] for key in FACTS})


class ImportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.db = Mock()
        self.enterContext(patch.object(imports, "read", return_value=DEMO))

    def test_team_cannot_upload_read_publish_or_access_import_evidence(self) -> None:
        for actor in (DEVELOPER, replace(CURATOR, scope="TEAM")):
            with self.assertRaisesRegex(Fault, "NOT_FOUND"):
                imports.submit(self.db, actor, "adr-cdc", "TEAM", 1, *fixture("adr-cdc"))
            with self.assertRaisesRegex(Fault, "NOT_FOUND"):
                imports.get(self.db, actor, uuid4())
            with self.assertRaisesRegex(Fault, "NOT_FOUND"):
                imports.snapshot(self.db, actor, {})
            with self.assertRaisesRegex(Fault, "NOT_FOUND"):
                imports.get_snapshot(self.db, actor, uuid4())
            self.assertIsNone(imports.evidence(self.db, actor, uuid4()))
        self.db.execute.assert_not_called()

    def test_file_tied_to_revision_scope_and_digest(self) -> None:
        raw, value = fixture("sockets")
        for scope, revision, source in (
            ("TEAM", 1, raw),
            ("FULL", 0, raw),
            ("FULL", 1, raw + b"edit"),
        ):
            with self.assertRaisesRegex(Fault, "INVALID_INPUT"):
                imports.submit(self.db, CURATOR, "sockets", scope, revision, source, value)
        self.db.execute.assert_not_called()

    def test_read_exposes_only_public_candidate_fields(self) -> None:
        iid, cid, eid = uuid4(), uuid4(), uuid4()
        rows = Mock()
        rows.fetchall.return_value = [(cid, eid, asdict(FACTS["sockets"]), "a" * 64)]
        self.db.execute.side_effect = [
            result(("sockets", "FULL", 3, "b" * 64, [])),
            rows,
            result(("a" * 64,)),
        ]
        data = imports.get(self.db, CURATOR, iid)
        self.assertEqual(
            self.db.execute.call_args_list[0].args[1],
            (iid, CURATOR.subject_id, CURATOR.epoch, CURATOR.project_id),
        )
        self.assertEqual(
            data,
            {
                "import_id": str(iid),
                "status": "PENDING",
                "candidates": [
                    {
                        "id": str(cid),
                        "assertion": "1. Правило WS-01",
                        "source": {
                            "id": str(eid),
                            "document": "sockets",
                            "revision": 3,
                            "page": 1,
                            "bbox": BOX,
                        },
                    }
                ],
            },
        )
        self.assertEqual(imports.evidence(self.db, CURATOR, eid), "a" * 64)
        self.assertEqual(
            self.db.execute.call_args.args[1],
            (eid, CURATOR.subject_id, CURATOR.epoch, CURATOR.project_id),
        )

    def test_unknown_import_and_snapshot_are_opaque(self) -> None:
        self.db.execute.return_value = result(None)
        with self.assertRaisesRegex(Fault, "NOT_FOUND"):
            imports.get(self.db, CURATOR, uuid4())
        with self.assertRaisesRegex(Fault, "NOT_FOUND"):
            imports.get_snapshot(self.db, CURATOR, uuid4())
        self.assertIsNone(imports.evidence(self.db, CURATOR, uuid4()))


class ApprovalTests(unittest.TestCase):
    def setUp(self) -> None:
        root = Path(self.enterContext(TemporaryDirectory()))
        self.drafts = {}
        ids = []
        for key in FACTS:
            doc = prepare_document(key, 1, *fixture(key), root=root)
            uid = uuid4()
            ids.append(str(uuid4()))
            self.drafts[uid] = imports.Draft(uid, key, doc, [{"id": ids[-1]}])
        self.body: dict[str, Any] = {
            "project_id": "quiz",
            "ruleset": DEMO.version,
            "imports": [str(i) for i in self.drafts],
            "approved": ids,
            "previous_id": None,
        }
        self.db = Mock()
        self.enterContext(patch.object(imports, "read", return_value=DEMO))

        def read(_: object, actor: Principal, uid: UUID) -> imports.Draft:
            return self.drafts[uid]

        self.enterContext(patch.object(imports, "_draft", side_effect=read))

        self.enterContext(
            patch.object(imports, "validate", side_effect=lambda b, r: validate(b, r, root))
        )

    def test_missing_extra_duplicate_or_foreign_approval_rejected(self) -> None:
        ids = self.body["approved"]
        for invalid in (
            ids[:-1],
            ids + [str(uuid4())],
            ids + [ids[0]],
            ids[:-1] + [str(uuid4())],
            ["broken"],
        ):
            with self.assertRaisesRegex(Fault, "INVALID_INPUT"):
                imports.snapshot(self.db, CURATOR, {**self.body, "approved": invalid})
        self.db.execute.assert_not_called()

    def test_unresolved_candidate_cannot_be_confirmed(self) -> None:
        arrow = next(d for d in self.drafts.values() if d.key == "delivery-flow")
        arrow.document["warnings"] = ["DIAGRAM_AMBIGUOUS_ARROW"]
        self.assertEqual(arrow.public()["status"], "FAILED")
        with self.assertRaisesRegex(Fault, "INVALID_INPUT"):
            imports.snapshot(self.db, CURATOR, self.body)
        self.db.execute.assert_not_called()

    def test_registration_reserves_real_uuid_and_replay_returns_same_id(self) -> None:
        uid = uuid4()
        self.db.execute.side_effect = [
            result((True,)),
            result(None),
            result((None,)),
            result(None),
            result((uid,)),
        ]
        with patch.object(imports, "load_batch") as load:
            snapshot = imports.snapshot(self.db, CURATOR, self.body)
        self.assertEqual(snapshot, {"snapshot_id": str(uid), "status": "BUILDING"})
        batch = self.db.execute.call_args_list[3].args[1][2].obj
        self.assertEqual(load.call_args.args[1], digest(batch))
        for key, doc in batch["documents"].items():
            self.assertEqual(
                doc.get("complete", False), key in ("connector-table", "delivery-flow")
            )
        for state in ("BUILDING", "ACTIVE"):
            self.db.execute.side_effect = [result((False,)), result((uid, state))]
            replay = imports.snapshot(self.db, CURATOR, self.body)
            self.assertEqual(replay, {"snapshot_id": str(uid), "status": state})

    def test_stale_previous_and_busy_publisher_are_conflicts(self) -> None:
        for lock, code in ((False, "CONFLICT"), (True, "STALE")):
            self.db.execute.side_effect = [result((lock,)), result(None), result((uuid4(),))]
            with self.assertRaisesRegex(Fault, code) as exc:
                imports.snapshot(self.db, CURATOR, self.body)
            self.assertEqual(exc.exception.status, 409)


class PublisherTests(unittest.TestCase):
    def setUp(self) -> None:
        try:
            from archguard.api import publisher
            from archguard.ingest import publish
        except ModuleNotFoundError as exc:
            if exc.name not in {"onnxruntime", "tokenizers", "numpy"}:
                raise
            raise unittest.SkipTest("Requires publisher dependencies") from exc
        self.publisher = publisher
        self.engine = publish
        self.db = MagicMock()

    def test_revocation_or_change_of_role_blocks_activation(self) -> None:
        for actor in (
            DEVELOPER,
            replace(CURATOR, epoch=2),
            replace(CURATOR, capabilities=frozenset({"review"})),
        ):
            with (
                patch.object(self.publisher, "current", return_value=actor),
                self.assertRaisesRegex(Fault, "NOT_FOUND"),
            ):
                self.publisher.authorize(self.db, CURATOR.subject_id, 1, "quiz")

    def test_before_activation_authorization_is_checked_again(self) -> None:
        denied = Mock(side_effect=Fault(404, "NOT_FOUND"))
        with (
            patch.object(self.engine, "curator", return_value=CURATOR.subject_id),
            patch.object(self.engine, "persist"),
            self.assertRaises(Fault),
        ):
            self.engine.activate(
                self.db, uuid4(), None, CURATOR.subject_id, [Mock(), Mock()], DEMO, denied
            )
        denied.assert_called_once_with(self.db)
        self.assertTrue(
            all("UPDATE" not in call.args[0] for call in self.db.execute.call_args_list)
        )

    def test_exhausted_worker_attempt_cannot_build_again(self) -> None:
        connection = self.enterContext(patch.object(self.engine, "connect"))
        connection.return_value.__enter__.return_value = self.db
        self.db.execute.side_effect = [result((True,)), result(None), result(None)]
        with (
            patch.object(self.engine, "build") as build,
            self.assertRaisesRegex(Rejected, "STALE_SNAPSHOT"),
        ):
            self.engine.publish("quiz", "b" * 64, None, pending=uuid4(), authorize=Mock())
        build.assert_not_called()
        self.assertIn("publish_attempt=2", self.db.execute.call_args.args[0])
