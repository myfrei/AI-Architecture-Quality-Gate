"""Admission, worker fencing and reauthorization of persisted review results."""

import unittest
from dataclasses import replace
from unittest.mock import MagicMock, Mock, patch
from uuid import uuid4

from examples.quiz.request import build

from archguard.agent.contracts import Outcome, Step
from archguard.api.reports import report
from archguard.ingest.models import digest

try:
    from archguard import telemetry
    from archguard.api import reviews, worker
    from archguard.api.access import Fault, Principal
except ModuleNotFoundError as exc:
    if exc.name not in {"psycopg", "numpy", "onnxruntime", "tokenizers"}:
        raise
    raise unittest.SkipTest("Requires review worker dependencies") from exc


from tests.projects.fixtures import demo

MANIFEST = demo()
ACTOR = Principal("quiz", uuid4(), uuid4(), "TEAM", 3, frozenset({"review"}))
CHUNK = uuid4()
FACT = uuid4()
PROOF = {
    "id": str(CHUNK),
    "assertion_id": str(FACT),
    "document": "adr-cdc",
    "revision": 1,
    "page": 1,
    "bbox": [0.0, 0.0, 1.0, 1.0],
}
VERSION = reviews.Version(
    uuid4(), uuid4(), "team-v1", {str(CHUNK): {**PROOF, "crop_hash": "a" * 64}}
)
BODY = build("P01")
PARENT = "00-" + "1" * 32 + "-" + "2" * 16 + "-01"
JOB = worker.Job(
    uuid4(),
    1,
    ACTOR.subject_id,
    ACTOR.scope_id,
    ACTOR.scope,
    ACTOR.epoch,
    VERSION.projection,
    VERSION.approval_hash,
    BODY,
    VERSION.snapshot,
    "b" * 64,
    "quiz",
    MANIFEST.version,
)
RAW = {
    "project_id": "quiz",
    "base_sha": BODY["base_sha"],
    "head_sha": BODY["head_sha"],
    "revision": VERSION.revision,
    "scope": "TEAM",
    "verdict": "BLOCK",
    "evidence": [PROOF],
    "findings": [
        {
            "outcome": "VIOLATION",
            "rule": "CDC-01",
            "file": "cdc/status.json",
            "line": 1,
            "reason": "New capture",
            "table": "notification.delivery",
            "sources": [PROOF],
        }
    ],
}


OUTCOME = Outcome(RAW, report(JOB.id, RAW, MANIFEST), (Step("guard", "TEMPLATE"),))


class ReviewTests(unittest.TestCase):
    def setUp(self) -> None:
        self.db = MagicMock()
        self.enterContext(patch.object(reviews, "read", return_value=MANIFEST))
        self.version = self.enterContext(patch.object(reviews, "version", return_value=VERSION))
        self.current = self.enterContext(patch.object(worker, "current", return_value=ACTOR))
        self.worker_version = self.enterContext(
            patch.object(worker, "version", return_value=VERSION)
        )
        self.cursor = self.db.execute.return_value
        self.cursor.rowcount = 1
        self.cursor.fetchone.return_value = (1,)

    def test_submit_checks_role_key_and_project_before_queue(self) -> None:
        for actor, key, body, code in (
            (replace(ACTOR, capabilities=frozenset()), "first-key", BODY, 404),
            (ACTOR, "first-key", {**BODY, "project_id": "foreign"}, 404),
            (ACTOR, "short", BODY, 422),
            (ACTOR, "first\nkey", BODY, 422),
        ):
            with self.subTest(key=key), self.assertRaises(Fault) as ctx:
                reviews.submit(self.db, actor, key, body)
            self.assertEqual(ctx.exception.status, code)
        self.db.execute.assert_not_called()

    def test_trace_context_is_optional_and_separate_from_request_and_response(self) -> None:
        for parent in (PARENT, None):
            with self.subTest(parent=parent):
                self.db.execute.reset_mock()
                self.cursor.fetchone.side_effect = [None, (0, 0), (JOB.id,)]
                code, ticket = reviews.submit(self.db, ACTOR, "first-key", BODY, parent)
                self.assertEqual(code, 202)
                self.assertEqual(ticket, {"review_id": str(JOB.id), "status": "QUEUED"})
                enqueue = self.db.execute.call_args_list[-2].args
                self.assertIn("review_input(review_id,body,traceparent)", enqueue[0])
                uid, payload, context = enqueue[1]
                self.assertEqual((uid, payload.obj, context), (JOB.id, BODY, parent))
                self.assertNotIn("traceparent", payload.obj)
                self.assertNotIn(PARENT, repr(replace(JOB, traceparent=parent)))

    def test_existing_key_replays_only_same_request_after_reauthorization(self) -> None:
        replayed = self.enterContext(patch.object(telemetry, "replayed"))
        for status, expected in (("QUEUED", 202), ("DONE", 200)):
            prior = (JOB.id, digest(BODY))
            result = {"scope": "TEAM", "status": status, "revision": VERSION.revision}
            self.cursor.fetchone.side_effect = [
                prior,
                (status, VERSION.projection, VERSION.approval_hash, result),
            ]
            code, report = reviews.submit(
                self.db, ACTOR, "first-key", dict(reversed(BODY.items())), PARENT
            )
            self.assertEqual((code, report["status"]), (expected, status))
        self.cursor.fetchone.side_effect = [prior]
        with self.assertRaisesRegex(Fault, "CONFLICT"):
            reviews.submit(self.db, ACTOR, "first-key", {**BODY, "task": "Other task"})
        self.cursor.fetchone.side_effect = [prior, None]
        with self.assertRaisesRegex(Fault, "NOT_FOUND"):
            reviews.submit(self.db, ACTOR, "first-key", BODY)
        self.assertEqual(replayed.call_count, 2)
        self.assertFalse(any("review_input" in c.args[0] for c in self.db.execute.call_args_list))

    def test_both_capacity_limits_apply_to_new_requests(self) -> None:
        for counts in (
            (reviews.MAX_PENDING, 0),
            (reviews.MAX_PER_SUBJECT, reviews.MAX_PER_SUBJECT),
        ):
            self.cursor.fetchone.side_effect = [None, counts]
            with self.assertRaisesRegex(Fault, "CAPACITY"):
                reviews.submit(self.db, ACTOR, "first-key", BODY)
        self.version.assert_not_called()

    def test_hidden_snapshot_change_preserves_team_report_and_link(self) -> None:
        self.version.return_value = replace(VERSION, snapshot=uuid4())
        body = {"scope": "TEAM", "status": "DONE", "revision": VERSION.revision}
        self.cursor.fetchone.side_effect = [
            ("DONE", VERSION.projection, VERSION.approval_hash, body),
            (VERSION.projection, VERSION.approval_hash, CHUNK, FACT),
        ]
        self.assertEqual(reviews.get(self.db, ACTOR, JOB.id), body)
        self.assertEqual(reviews.evidence(self.db, ACTOR, uuid4()), "a" * 64)

    def test_missing_approval_invalidates_report_and_link(self) -> None:
        self.version.return_value = replace(VERSION, proofs={})
        self.cursor.fetchone.side_effect = [
            ("DONE", VERSION.projection, VERSION.approval_hash, {}),
            (VERSION.projection, VERSION.approval_hash, CHUNK, FACT),
        ]
        with self.assertRaisesRegex(Fault, "STALE"):
            reviews.get(self.db, ACTOR, JOB.id)
        self.assertIsNone(reviews.evidence(self.db, ACTOR, uuid4()))

    @staticmethod
    def queued_row(attempt: int, expired: bool = False) -> tuple[object, ...]:
        return (
            JOB.id,
            attempt,
            ACTOR.subject_id,
            ACTOR.scope_id,
            ACTOR.scope,
            ACTOR.epoch,
            VERSION.projection,
            VERSION.approval_hash,
            BODY,
            digest(BODY),
            expired,
            JOB.snapshot_id,
            JOB.rule_hash,
            PARENT,
            1.25,
            "quiz",
            MANIFEST.version,
        )

    def test_second_expiry_ends_in_failure(self) -> None:
        discard = self.enterContext(patch.object(telemetry, "discard"))
        for attempt in (0, 1, 2):
            self.cursor.fetchone.return_value = self.queued_row(attempt)
            claimed = worker.claim(self.db)
            if attempt == 2:
                self.assertIsNone(claimed)
                self.assertEqual(self.db.execute.call_args.args[1][-1], "review.failed")
                discard.assert_called_once_with(PARENT, 2, 1.25, "failed")
            else:
                self.assertEqual(
                    claimed,
                    replace(JOB, attempt=attempt + 1, traceparent=PARENT, queue_seconds=1.25),
                )
                discard.assert_not_called()

    def test_expired_session_is_discarded_without_starting_agent(self) -> None:
        self.cursor.fetchone.return_value = self.queued_row(0, expired=True)
        engine = Mock()
        with (
            patch.object(telemetry, "execution") as execution,
            patch.object(telemetry, "discard") as discard,
        ):
            self.assertFalse(worker.run_one(self.db, engine))
        execution.assert_not_called()
        engine.review.assert_not_called()
        discard.assert_called_once_with(PARENT, 0, 1.25, "stale")

    def test_revocation_or_scope_change_never_persists_result(self) -> None:
        with patch.object(worker, "_save") as save:
            self.current.side_effect = [
                Fault(404, "NOT_FOUND"),
                replace(ACTOR, epoch=4),
                replace(ACTOR, scope_id=uuid4()),
            ]
            for _ in range(3):
                self.assertFalse(worker.finish(self.db, JOB, OUTCOME))
                self.assertEqual(self.db.execute.call_args.args[1][-1], "review.stale")
            save.assert_not_called()

    def test_lease_fence_checks_before_and_after_persistence(self) -> None:
        self.cursor.fetchone.return_value = None
        with patch.object(worker, "_save") as save:
            self.assertFalse(worker.finish(self.db, JOB, OUTCOME))
            save.assert_not_called()
            self.cursor.fetchone.return_value = (1,)
            self.cursor.rowcount = 0
            self.assertFalse(worker.renew(self.db, JOB))
            self.assertFalse(worker.finish(self.db, JOB, OUTCOME))
            save.assert_called_once()
            # A late final UPDATE must roll back staged rows rather than commit them.
            txn = self.db.transaction.return_value
            self.assertIs(txn.__exit__.call_args.args[0], worker._LostLease)

    def test_unverified_source_and_wrong_sha_are_rejected(self) -> None:
        wrong = {**PROOF, "page": 2}
        for data in (
            {**RAW, "evidence": [wrong]},
            {**RAW, "head_sha": "0" * 64},
            {**RAW, "scope": "FULL"},
            {**RAW, "revision": "other"},
        ):
            self.assertFalse(worker._attested(JOB, VERSION, data))

    def test_public_references_are_local_to_each_report(self) -> None:
        with patch.object(worker, "_save", wraps=worker._save) as save:
            self.assertTrue(worker.finish(self.db, JOB, OUTCOME))
            second = replace(JOB, id=uuid4())
            self.assertTrue(
                worker.finish(
                    self.db, second, replace(OUTCOME, public=report(second.id, RAW, MANIFEST))
                )
            )
            handles = [c.args[-1]["findings"][0]["sources"][0]["id"] for c in save.call_args_list]
            self.assertEqual(len(set(handles)), 2)
            self.assertNotIn(str(CHUNK), handles)
            self.assertEqual(PROOF["id"], str(CHUNK))

    def test_engine_failure_has_no_verdict(self) -> None:
        engine = Mock()
        engine.review.side_effect = RuntimeError("private content")
        with (
            patch.object(worker, "claim", return_value=JOB),
            patch.object(worker, "_save") as save,
            patch.object(telemetry, "execution") as execution,
        ):
            self.assertTrue(worker.run_one(self.db, engine))
            save.assert_not_called()
        self.assertEqual(self.db.execute.call_args.args[1][-1], "review.failed")
        execution.assert_called_once_with(None, 1, 0.0)
        execution.return_value.__enter__.return_value.outcome.assert_called_once_with("failed")
        execution.return_value.__exit__.assert_called_once_with(None, None, None)

    def test_worker_attributes_result_to_claimed_attempt_only(self) -> None:
        job = replace(JOB, attempt=2, traceparent=PARENT, queue_seconds=0.25)
        engine = Mock()
        engine.review.return_value = OUTCOME
        for saved, remaining, outcome in (
            (True, None, "done"),
            (False, ("STALE",), "stale"),
            (False, ("RUNNING",), "lost"),
            (False, None, "lost"),
        ):
            with (
                self.subTest(remaining=remaining, saved=saved),
                patch.object(worker, "claim", return_value=job),
                patch.object(worker, "finish", return_value=saved) as finish,
                patch.object(telemetry, "execution") as execution,
            ):
                self.cursor.fetchone.return_value = remaining
                self.assertTrue(worker.run_one(self.db, engine))
                finish.assert_called_once_with(self.db, job, OUTCOME)
                execution.assert_called_once_with(PARENT, 2, 0.25)
                execution.return_value.__enter__.return_value.outcome.assert_called_once_with(
                    outcome
                )
                if not saved:
                    self.assertEqual(self.db.execute.call_args.args[1], (job.id, job.attempt))
