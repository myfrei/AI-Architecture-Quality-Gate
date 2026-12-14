"""Resume queued approvals using the same publication lock as the local CLI."""

import logging
import time
from pathlib import Path
from uuid import UUID

from archguard.ingest.batch import Rejected
from archguard.ingest.database import Database, connect
from archguard.ingest.publish import publish

from .access import Fault, current

_READY = Path("/tmp/ready")
_LOG = logging.getLogger(__name__)


def authorize(db: Database, subject_id: UUID, epoch: int, project_id: str) -> None:
    actor = current(db, subject_id, project_id)
    if actor.scope != "FULL" or actor.epoch != epoch:
        raise Fault(404, "NOT_FOUND")
    actor.require("publish")
    actor.require("import")


def run_once(db: Database) -> bool:
    row = db.execute("""
        SELECT id,batch_id,previous_id::text,confirmed_by,publication_epoch,project_id FROM snapshot
        WHERE publication_epoch IS NOT NULL AND status='BUILDING'
        ORDER BY created_at LIMIT 1
    """).fetchone()
    if not row:
        return False
    snapshot, batch, previous, subject, epoch, project_id = row
    # The second check runs inside the final switch transaction.
    try:
        publish(
            project_id,
            batch,
            previous,
            pending=snapshot,
            authorize=lambda conn: authorize(conn, subject, epoch, project_id),
        )
    except Rejected as exc:
        if str(exc) == "PUBLISH_BUSY":
            return False
        _LOG.warning("Publication rejected")
    except Fault:
        _LOG.warning("Publication authorization changed")
    return True


def main() -> None:
    while True:
        try:
            with connect("ingest") as db:
                while True:
                    busy = run_once(db)
                    _READY.touch()
                    if not busy:
                        time.sleep(1)
        except Exception:
            # Never log connection parameters, document data, SQL or model diagnostics.
            _LOG.error("Publication worker unavailable")
            time.sleep(3)


if __name__ == "__main__":
    main()
