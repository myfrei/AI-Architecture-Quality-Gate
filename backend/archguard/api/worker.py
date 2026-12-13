"""Leased PostgreSQL review worker. No open SQL transaction during model inference."""

import time
from dataclasses import dataclass
from pathlib import Path
from threading import Event, Thread
from typing import Any
from uuid import UUID, uuid4

import psycopg
from psycopg.types.json import Jsonb

from archguard.ingest.database import Database
from archguard.ingest.models import digest
from archguard.retrieval.models import Unavailable
from archguard.retrieval.reviewer import Reviewer

from .access import Fault, agent_db, current
from .reports import report
from .reviews import Version, version

READY = Path("/tmp/ready")


@dataclass(frozen=True)
class Job:
    id: UUID
    attempt: int
    subject_id: UUID
    scope_id: UUID
    scope: str
    epoch: int
    projection_id: UUID
    approval_hash: str
    body: dict[str, str]


def _authorized(db: Database, job: Job) -> Version | None:
    try:
        actor = current(db, job.subject_id)
        actor.require("review")
    except Fault as exc:
        if exc.status == 404:
            return None
        raise
    if (actor.epoch, actor.scope_id, actor.scope) != (job.epoch, job.scope_id, job.scope):
        return None
    visible = version(db, actor.scope_id)
    if visible is None or not visible.matches(job.projection_id, job.approval_hash):
        return None
    return visible


def _release(db: Database, job: Job, status: str) -> None:
    db.execute("DELETE FROM review_input WHERE review_id=%s", (job.id,))
    db.execute(
        """INSERT INTO audit_event(project_id,review_id,actor_ref,action)
           VALUES ('quiz',%s,%s,%s)""",
        (job.id, job.subject_id, "review." + status.lower()),
    )


def _stop(db: Database, job: Job, status: str) -> bool:
    changed = db.execute(
        """
        UPDATE review SET status=%s,lease_until=NULL
        WHERE id=%s AND attempt=%s AND status='RUNNING' AND lease_until>clock_timestamp()
        """,
        (status, job.id, job.attempt),
    )
    if changed.rowcount != 1:
        return False
    _release(db, job, status)
    return True


def claim(db: Database) -> Job | None:
    with db.transaction():
        row = db.execute(
            """
            SELECT r.id,r.attempt,r.subject_id,r.scope_id,sc.label,r.acl_epoch,
                   r.projection_id,r.approval_hash,i.body,r.request_hash,
                   s.expires_at<=clock_timestamp()
            FROM review r
            JOIN review_input i ON i.review_id=r.id
            JOIN review_session s ON s.id=r.session_id
            JOIN scope sc ON sc.id=r.scope_id
            WHERE r.project_id='quiz' AND
              (r.status='QUEUED' OR (r.status='RUNNING' AND r.lease_until<=clock_timestamp()))
            ORDER BY r.created_at,r.id LIMIT 1 FOR UPDATE OF r SKIP LOCKED
            """
        ).fetchone()
        if row is None:
            return None
        job = Job(row[0], row[1] + 1, row[2], row[3], row[4], row[5], row[6], row[7], row[8])
        if job.attempt > 2 or digest(job.body) != row[9]:
            status = "FAILED"
        elif row[10] or _authorized(db, job) is None:
            status = "STALE"
        else:
            db.execute(
                """UPDATE review SET status='RUNNING',attempt=%s,
                       lease_until=clock_timestamp()+interval '30 seconds' WHERE id=%s""",
                (job.attempt, job.id),
            )
            return job
        db.execute("UPDATE review SET status=%s,lease_until=NULL WHERE id=%s", (status, job.id))
        _release(db, job, status)
        return None


def renew(db: Database, job: Job) -> bool:
    with db.transaction():
        if _authorized(db, job) is None:
            _stop(db, job, "STALE")
            return False
        return (
            db.execute(
                """
            UPDATE review SET lease_until=clock_timestamp()+interval '30 seconds'
            WHERE id=%s AND attempt=%s AND status='RUNNING' AND lease_until>clock_timestamp()
            """,
                (job.id, job.attempt),
            ).rowcount
            == 1
        )


def _heartbeat(job: Job, stop: Event) -> None:
    while not stop.wait(10):
        try:
            with agent_db() as db:
                if not renew(db, job):
                    return
            READY.touch()
        except (psycopg.Error, OSError, Fault):
            # A failed heartbeat never extends a lease. Completion still checks the fence.
            return


def _attested(job: Job, visible: Version, raw: dict[str, Any]) -> bool:
    if (
        raw["scope"] != job.scope
        or raw["revision"] != visible.revision
        or raw["base_sha"] != job.body["base_sha"]
        or raw["head_sha"] != job.body["head_sha"]
    ):
        return False
    for ref in raw["evidence"]:
        proof = visible.proofs.get(ref["id"])
        if proof is None or {**ref, "crop_hash": proof["crop_hash"]} != proof:
            return False
    return True


def _save(db: Database, job: Job, visible: Version, body: dict[str, Any]) -> None:
    # Expose opaque, report-local handles only for citations in public findings.
    links: dict[str, UUID] = {}
    for finding in body["findings"]:
        row = db.execute(
            """INSERT INTO finding(projection_id,review_id,rule_id,file,line,outcome,reason)
               VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
            (
                job.projection_id,
                job.id,
                finding.get("rule"),
                finding["file"],
                finding["line"],
                finding["outcome"],
                finding["reason"],
            ),
        ).fetchone()
        if row is None:
            raise RuntimeError("Missing finding")
        for source in finding["sources"]:
            chunk = source["id"]
            assertion = visible.proofs[chunk]["assertion_id"]
            db.execute(
                """INSERT INTO finding_fact(projection_id,finding_id,assertion_id)
                   VALUES (%s,%s,%s)""",
                (job.projection_id, row[0], assertion),
            )
            if chunk not in links:
                links[chunk] = uuid4()
                db.execute(
                    """INSERT INTO review_reference(id,review_id,projection_id,assertion_id,chunk_id)
                       VALUES (%s,%s,%s,%s,%s)""",
                    (links[chunk], job.id, job.projection_id, assertion, chunk),
                )
            source["id"] = str(links[chunk])
    db.execute("INSERT INTO review_output(review_id,body) VALUES (%s,%s)", (job.id, Jsonb(body)))


class _LostLease(Exception):
    pass


def finish(db: Database, job: Job, raw: dict[str, Any]) -> bool:
    body = report(job.id, raw)
    try:
        with db.transaction():
            owner = db.execute(
                """
                SELECT 1 FROM review WHERE id=%s AND attempt=%s AND status='RUNNING'
                  AND lease_until>clock_timestamp() FOR UPDATE
                """,
                (job.id, job.attempt),
            ).fetchone()
            if owner is None:
                return False
            visible = _authorized(db, job)
            if visible is None or not _attested(job, visible, raw):
                _stop(db, job, "STALE")
                return False
            _save(db, job, visible, body)
            _release(db, job, "DONE")
            changed = db.execute(
                """
                UPDATE review SET status='DONE',lease_until=NULL,verdict=%s,explanation_mode=%s
                WHERE id=%s AND attempt=%s AND status='RUNNING' AND lease_until>clock_timestamp()
                """,
                (body["verdict"], body["explanation_mode"], job.id, job.attempt),
            )
            if changed.rowcount != 1:
                raise _LostLease
    except _LostLease:
        # Roll back citations and the result if the lease expired during persistence.
        return False
    return True


def run_one(db: Database, reviewer: Reviewer) -> bool:
    job = claim(db)
    if job is None:
        return False
    stop = Event()
    thread = Thread(target=_heartbeat, args=(job, stop), daemon=True)
    thread.start()
    try:
        raw = reviewer.review(job.body, scope=job.scope)
        finish(db, job, raw)
    except Exception as exc:
        # Do not log exceptions that may contain SQL parameters, source text or credentials.
        stale = isinstance(exc, Unavailable) and str(exc) == "STALE_PROJECTION"
        with db.transaction():
            _stop(db, job, "STALE" if stale else "FAILED")
    finally:
        stop.set()
        thread.join(timeout=1)
    return True


def main() -> None:
    reviewer = Reviewer()
    while True:
        try:
            with agent_db() as db:
                while True:
                    worked = run_one(db, reviewer)
                    READY.touch()
                    if not worked:
                        time.sleep(0.5)
        except (psycopg.Error, OSError, Fault):
            time.sleep(1)


if __name__ == "__main__":
    main()
