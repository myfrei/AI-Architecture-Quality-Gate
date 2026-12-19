"""Run explicitly inside a disposable publisher job with two reviewed synthetic batches."""

import sys
import unittest
from typing import Any
from unittest.mock import patch
from uuid import uuid4

from archguard.ingest import indexes
from archguard.ingest.batch import Rejected
from archguard.ingest.database import connect, head, load_batch
from archguard.ingest.publish import publish


class PublicationTest(unittest.TestCase):
    def test_isolation_and_recovery(self) -> None:
        first, second = sys.argv[1:]
        with connect("ingest") as db:
            names: dict[str, str] = dict(
                db.execute(
                    "SELECT label,collection_name FROM scope WHERE project_id='quiz'"
                ).fetchall()
            )
            self.assertEqual(set(names), {"TEAM", "FULL"})
            before = head(db, "quiz")
            self.assertIn(before["batch"], (None, first))
            docs = load_batch(db, first, "quiz")["documents"]
            changed = load_batch(db, second, "quiz")["documents"]
            self.assertNotEqual(first, second)
            for key, doc in docs.items():
                self.assertEqual(doc["sha256"], changed[key]["sha256"])
            self.assertEqual(docs["adr-cdc"], changed["adr-cdc"])
            active = publish("quiz", first, None)
            self.assertEqual(active, publish("quiz", first, None))
            views = active["projections"]
            team_count = 5 if "ownership" in docs else 1
            full_count = 10 if "sockets" in docs else 5
            self.assertEqual(views["TEAM"]["chunks"], team_count)
            self.assertEqual(views["FULL"]["chunks"], full_count)
            facts = db.execute(
                """
                SELECT s.label,a.subject,a.predicate,a.object,c.page
                FROM snapshot_projection sp JOIN scope s ON s.id=sp.scope_id
                JOIN assertion a ON a.projection_id=sp.projection_id
                JOIN evidence e ON e.assertion_id=a.id JOIN chunk c ON c.id=e.chunk_id
                WHERE sp.snapshot_id=%s AND a.state='APPROVED' AND c.crop_hash IS NOT NULL
            """,
                (active["snapshot"],),
            ).fetchall()
            self.assertEqual(
                [r[1:] for r in facts if r[0] == "TEAM" and r[2] != "OWNS"],
                [("CDC-01", "APPLIES_TO", "status", 1)],
            )
            self.assertIn(("FULL", "notification.status", "CONSUMED_BY", "worker", 2), facts)
            self.assertIn(("FULL", "worker", "WRITES", "notification.delivery", 1), facts)
            self.assertEqual(len(facts), team_count + full_count)
            with db.transaction():
                db.execute("SELECT pg_advisory_xact_lock(hashtextextended('quiz.publish',0))")
                with self.assertRaisesRegex(Rejected, "PUBLISH_BUSY"):
                    publish("quiz", second, active["snapshot"])
            with self.assertRaisesRegex(Rejected, "UNKNOWN_BATCH"):
                publish("quiz", "0" * 64, active["snapshot"])
            with self.assertRaisesRegex(Rejected, "STALE_SNAPSHOT"):
                publish("quiz", second, str(uuid4()))
            self.assertEqual(head(db, "quiz"), active)
            calls = []
            request = indexes._request

            def interrupt(
                host: str,
                port: int,
                auth: dict[str, str],
                path: str,
                body: dict[str, Any],
                method: str = "POST",
            ) -> dict[str, Any]:
                if host == "qdrant":
                    calls.append(path)
                    if method == "PUT" and f"/{names['FULL']}/" in path:
                        raise RuntimeError("Simulated unavailable FULL index")
                return request(host, port, auth, path, body, method)

            with (
                patch.object(indexes, "_request", side_effect=interrupt),
                self.assertRaisesRegex(RuntimeError, "Simulated unavailable FULL index"),
            ):
                publish("quiz", second, active["snapshot"])
            self.assertIn(f"/collections/{names['TEAM']}/points/scroll", calls)
            self.assertEqual(head(db, "quiz"), active)
            self.assertIsNotNone(
                db.execute(
                    """
                SELECT id FROM snapshot WHERE project_id='quiz' AND batch_id=%s AND status='FAILED'
            """,
                    (second,),
                ).fetchone()
            )
            recovered = publish("quiz", second, active["snapshot"])
            self.assertEqual(recovered, publish("quiz", second, active["snapshot"]))
            self.assertNotEqual(active["snapshot"], recovered["snapshot"])
            self.assertEqual(views["TEAM"], recovered["projections"]["TEAM"])
            self.assertNotEqual(views["FULL"]["id"], recovered["projections"]["FULL"]["id"])
            self.assertEqual(head(db, "quiz"), recovered)
            self.assertEqual(
                db.execute(
                    """
                SELECT status FROM snapshot WHERE id=%s
            """,
                    (active["snapshot"],),
                ).fetchone(),
                ("RETIRED",),
            )


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]], verbosity=2)
