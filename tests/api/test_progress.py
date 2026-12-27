"""SSE exposes stages only while the caller still owns the current projection."""

import asyncio
import unittest
from dataclasses import replace
from unittest.mock import AsyncMock, MagicMock, patch

try:
    from archguard.api import http, reviews, worker
    from archguard.api.access import Fault
except ModuleNotFoundError as exc:
    if exc.name not in {"psycopg", "fastapi", "numpy", "onnxruntime", "tokenizers"}:
        raise
    raise unittest.SkipTest("Requires API and worker dependencies") from exc

from tests.api.test_reviews import ACTOR, JOB, VERSION


class ProgressTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.db = MagicMock()
        self.cursor = self.db.execute.return_value
        self.cursor.fetchone.return_value = (
            "RUNNING",
            VERSION.projection,
            VERSION.approval_hash,
            1,
            ["authorize"],
        )
        self.request = MagicMock()
        self.request.state.actor = ACTOR
        self.request.is_disconnected = AsyncMock(return_value=False)
        self.enterContext(patch.object(reviews, "version", return_value=VERSION))
        self.enterContext(patch.object(asyncio, "sleep", new_callable=AsyncMock))

    def test_progress_uses_owner_epoch_and_approved_projection_without_loading_report(self) -> None:
        self.assertEqual(
            reviews.progress(self.db, ACTOR, JOB.id), reviews.Progress(1, ("authorize",), False)
        )
        query, args = self.db.execute.call_args.args
        self.assertNotIn("review_output", query)
        self.assertEqual(
            args, (JOB.id, ACTOR.project_id, ACTOR.subject_id, ACTOR.scope_id, ACTOR.epoch)
        )
        self.cursor.fetchone.return_value = None
        with self.assertRaisesRegex(Fault, "NOT_FOUND"):
            reviews.progress(self.db, ACTOR, JOB.id)
        self.cursor.fetchone.return_value = ("DONE", VERSION.projection, "bad", 1, ["guard"])
        with self.assertRaisesRegex(Fault, "STALE"):
            reviews.progress(self.db, ACTOR, JOB.id)

    def test_expired_attempt_cannot_emit_updates(self) -> None:
        self.cursor.rowcount = 0
        with self.assertRaises(worker._LostLease):
            worker._stage(self.db, JOB, "graph")
        query, args = self.db.execute.call_args.args
        self.assertIn("lease_until>clock_timestamp()", query)
        self.assertEqual(args, ("graph", JOB.id, JOB.attempt))

    async def test_resume_loop_and_new_attempt_never_emit_the_report(self) -> None:
        first = reviews.Progress(1, ("authorize", "retrieve"), False)
        later = [
            reviews.Progress(1, ("authorize", "retrieve", "graph", "retrieve"), False),
            reviews.Progress(2, ("authorize", "retrieve", "decide", "guard"), True),
        ]
        with patch.object(http, "_authorized", side_effect=later):
            payload = "".join(
                [item async for item in http._events(self.request, first, MagicMock())]
            )
        self.assertEqual(payload.count("data: authorize"), 2)
        self.assertEqual(payload.count("data: retrieve"), 3)
        self.assertEqual(payload.count("data: graph"), 1)
        self.assertTrue(payload.endswith("event: end\ndata: recheck\n\n"))

    async def test_reauthorize_every_batch_and_close_on_role_change(self) -> None:
        first = reviews.Progress(1, ("authorize",), False)
        read = MagicMock()
        with (
            patch.object(http, "connect"),
            patch.object(
                http, "authenticate", return_value=replace(ACTOR, epoch=ACTOR.epoch + 1)
            ) as auth,
            patch.object(http, "_record_denial") as denied,
        ):
            payload = "".join([item async for item in http._events(self.request, first, read)])
        auth.assert_called_once()
        denied.assert_called_once()
        read.assert_not_called()
        self.assertEqual(
            payload, ": connected\n\nevent: stage\ndata: authorize\n\nevent: end\ndata: recheck\n\n"
        )

    async def test_invalid_stage_and_closed_connection(self) -> None:
        for stages in (("guard\ndata: SECRET",), ("graph",) * 9):
            first = reviews.Progress(1, stages, True)
            payload = "".join(
                [item async for item in http._events(self.request, first, MagicMock())]
            )
            self.assertNotIn("event: stage", payload)
            self.assertNotIn("SECRET", payload)
        self.request.is_disconnected.return_value = True
        first = reviews.Progress(1, (), False)
        with patch.object(http, "_authorized") as check:
            async for _ in http._events(self.request, first, MagicMock()):
                pass
            check.assert_not_called()
