"""Review admission and owner-bound reads. All calls run inside the API transaction."""

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from archguard import telemetry
from archguard.ingest.database import Database
from archguard.ingest.models import digest
from archguard.policy.engine import verify_request
from archguard.projects.registry import read

from .access import Fault, Principal

MAX_PENDING = 64
MAX_PER_SUBJECT = 16


@dataclass(frozen=True)
class Version:
    snapshot: UUID
    projection: UUID
    revision: str
    proofs: dict[str, dict[str, Any]]

    @property
    def approval_hash(self) -> str:
        # Absence proofs also depend on edges that do not appear in the public report.
        return digest(self.proofs)

    def matches(self, projection: UUID, approval_hash: str) -> bool:
        return self.projection == projection and self.approval_hash == approval_hash


def version(db: Database, scope_id: UUID, project_id: str) -> Version | None:
    rows = db.execute(
        """
        SELECT sp.snapshot_id, sp.projection_id, pr.revision, e.chunk_id, e.assertion_id,
               e.doc_key, e.document_revision, e.page, e.bbox, e.crop_hash
        FROM project p
        JOIN snapshot_projection sp ON sp.snapshot_id=p.active_snapshot_id
        JOIN projection pr ON pr.id=sp.projection_id
        LEFT JOIN active_evidence e ON e.projection_id=sp.projection_id
            AND e.scope_id=sp.scope_id AND e.project_id=p.id
        WHERE p.id=%s AND sp.scope_id=%s
        """,
        (project_id, scope_id),
    ).fetchall()
    if not rows:
        return None
    proofs = {}
    for row in rows:
        if row[3] is None:
            continue
        chunk_id = str(row[3])
        if chunk_id in proofs:
            raise Fault(503, "UNAVAILABLE")
        proofs[chunk_id] = {
            "id": chunk_id,
            "assertion_id": str(row[4]),
            "document": row[5],
            "revision": row[6],
            "page": row[7],
            "bbox": row[8],
            "crop_hash": row[9],
        }
    first = rows[0]
    return Version(first[0], first[1], first[2], proofs)


@dataclass(frozen=True)
class Progress:
    attempt: int
    stages: tuple[str, ...]
    finished: bool


def _owned(
    db: Database, actor: Principal, review_id: UUID, *, progress: bool
) -> tuple[str, Version, list[Any]]:
    actor.require("review")
    # Share the visibility check with GET. Streaming never fetches a result body.
    fields = "r.attempt,r.stages" if progress else "o.body"
    join = "" if progress else "LEFT JOIN review_output o ON o.review_id=r.id"
    row = db.execute(
        f"""
        SELECT r.status,r.projection_id,r.approval_hash,{fields}
        FROM review r JOIN review_session s ON s.id=r.session_id
        {join}
        WHERE r.id=%s AND r.project_id=%s AND r.subject_id=%s AND r.scope_id=%s
          AND r.acl_epoch=%s AND s.expires_at>clock_timestamp()
        """,
        (review_id, actor.project_id, actor.subject_id, actor.scope_id, actor.epoch),
    ).fetchone()
    if row is None:
        raise Fault(404, "NOT_FOUND")
    status, projection, approval_hash, *values = row
    visible = version(db, actor.scope_id, actor.project_id)
    if status == "STALE" or visible is None or not visible.matches(projection, approval_hash):
        raise Fault(409, "STALE")
    return status, visible, values


def progress(db: Database, actor: Principal, review_id: UUID) -> Progress:
    status, _, (attempt, stages) = _owned(db, actor, review_id, progress=True)
    return Progress(attempt, tuple(stages), status in {"DONE", "FAILED"})


def get(db: Database, actor: Principal, review_id: UUID) -> dict[str, Any]:
    status, visible, (body,) = _owned(db, actor, review_id, progress=False)
    if status != "DONE":
        return {"review_id": str(review_id), "status": status}
    if not body or body["scope"] != actor.scope or body["revision"] != visible.revision:
        raise Fault(409, "STALE")
    return dict(body)


def evidence(db: Database, actor: Principal, evidence_id: UUID) -> str | None:
    if "review" not in actor.capabilities:
        return None
    row = db.execute(
        """
        SELECT r.projection_id,r.approval_hash,ref.chunk_id,ref.assertion_id
        FROM review_reference ref
        JOIN review r ON r.id=ref.review_id
        JOIN review_session s ON s.id=r.session_id
        WHERE ref.id=%s AND r.project_id=%s AND r.status='DONE'
          AND r.subject_id=%s AND r.scope_id=%s AND r.acl_epoch=%s
          AND s.expires_at>clock_timestamp()
        """,
        (evidence_id, actor.project_id, actor.subject_id, actor.scope_id, actor.epoch),
    ).fetchone()
    if row is None:
        return None
    visible = version(db, actor.scope_id, actor.project_id)
    if visible is None or not visible.matches(row[0], row[1]):
        return None
    proof = visible.proofs.get(str(row[2]))
    if not proof or proof["assertion_id"] != str(row[3]):
        return None
    return str(proof["crop_hash"])


def submit(
    db: Database,
    actor: Principal,
    key: str,
    request: dict[str, str],
    traceparent: str | None = None,
) -> tuple[int, dict[str, Any]]:
    actor.require("review")
    if request.get("project_id") != actor.project_id:
        raise Fault(404, "NOT_FOUND")
    if not 8 <= len(key) <= 128 or not key.strip() or not key.isprintable():
        raise Fault(422, "INVALID_INPUT")
    fingerprint = digest(request)

    # Serialize only admission, not execution. A retry bypasses both capacity limits.
    db.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
        (actor.project_id + ".review.admission",),
    )
    prior = db.execute(
        """
        SELECT id,request_hash FROM review
        WHERE project_id=%s AND subject_id=%s AND scope_id=%s
          AND acl_epoch=%s AND idempotency_key=%s
        """,
        (actor.project_id, actor.subject_id, actor.scope_id, actor.epoch, key),
    ).fetchone()
    if prior:
        if prior[1] != fingerprint:
            raise Fault(409, "CONFLICT")
        result = get(db, actor, prior[0])
        telemetry.replayed()
        return (200 if result["status"] == "DONE" else 202), result

    counts = db.execute(
        """
        SELECT count(*), count(*) FILTER (WHERE subject_id=%s) FROM review
        WHERE project_id=%s AND status IN ('QUEUED','RUNNING')
        """,
        (actor.subject_id, actor.project_id),
    ).fetchone()
    if not counts or counts[0] >= MAX_PENDING or counts[1] >= MAX_PER_SUBJECT:
        raise Fault(429, "CAPACITY")
    visible = version(db, actor.scope_id, actor.project_id)
    if visible is None:
        raise Fault(503, "UNAVAILABLE")

    # Verify against the same immutable snapshot that goes into the lease.
    project = read(db, actor.project_id, snapshot=visible.snapshot)
    verify_request(project, request)
    row = db.execute(
        """
        WITH s AS (
            INSERT INTO review_session(project_id,subject_id,scope_id,expires_at)
            VALUES (%s,%s,%s,clock_timestamp()+interval '24 hours')
            RETURNING id,project_id,subject_id,scope_id
        )
        INSERT INTO review(project_id,subject_id,scope_id,session_id,snapshot_id,projection_id,
                           acl_epoch,idempotency_key,request_hash,base_sha,head_sha,approval_hash)
        SELECT project_id,subject_id,scope_id,id,%s,%s,%s,%s,%s,%s,%s,%s FROM s
        RETURNING id
        """,
        (
            actor.project_id,
            actor.subject_id,
            actor.scope_id,
            visible.snapshot,
            visible.projection,
            actor.epoch,
            key,
            fingerprint,
            request["base_sha"],
            request["head_sha"],
            visible.approval_hash,
        ),
    ).fetchone()
    if not row:
        raise Fault(503, "UNAVAILABLE")
    db.execute(
        "INSERT INTO review_input(review_id,body,traceparent) VALUES (%s,%s,%s)",
        (row[0], Jsonb(request), traceparent),
    )
    db.execute(
        "INSERT INTO audit_event(project_id,review_id,actor_ref,action) VALUES (%s,%s,%s,'review.queued')",
        (actor.project_id, row[0], actor.subject_id),
    )
    return 202, {"review_id": str(row[0]), "status": "QUEUED"}
