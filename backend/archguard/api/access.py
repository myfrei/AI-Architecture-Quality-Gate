"""Resolve credentials and current project membership in a short database transaction."""

import hashlib
import re
from dataclasses import dataclass
from uuid import UUID

from archguard.ingest.database import Database, connect


class Fault(Exception):
    """Only these public codes and a random request ID may cross the HTTP boundary."""

    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code


@dataclass(frozen=True, slots=True)
class Principal:
    project_id: str
    subject_id: UUID
    scope_id: UUID
    scope: str
    epoch: int
    capabilities: frozenset[str]

    def require(self, capability: str) -> None:
        if capability not in self.capabilities:
            raise Fault(404, "NOT_FOUND")


def agent_db() -> Database:
    return connect("agent", queue_writer=True)


def _lock(db: Database) -> None:
    db.execute("SELECT pg_advisory_xact_lock_shared(hashtextextended('archguard.access',0))")


def current(db: Database, subject_id: UUID, project_id: str) -> Principal:
    # Serialize the short authorization/commit section with revocations. No lock during inference.
    _lock(db)
    rows = db.execute(
        """
        SELECT s.id,s.label,p.acl_epoch+coalesce(v.version,0),r.capabilities
        FROM project p JOIN membership m ON m.project_id=p.id
        JOIN app_role r ON r.id=m.role_id AND r.project_id=p.id
        JOIN role_scope rs ON rs.role_id=r.id AND rs.project_id=p.id
        JOIN scope s ON s.id=rs.scope_id AND s.project_id=p.id
        LEFT JOIN subject_revision v ON v.subject_id=m.subject_id AND v.project_id=p.id
        WHERE p.id=%s AND m.subject_id=%s AND 'review'=ANY(r.capabilities)
        ORDER BY (s.label='FULL') DESC, r.id
    """,
        (project_id, subject_id),
    ).fetchall()
    if not rows:
        raise Fault(404, "NOT_FOUND")
    scope_id, label, version, _ = rows[0]
    capabilities = frozenset(cap for row in rows if row[0] == scope_id for cap in row[3])
    return Principal(project_id, subject_id, scope_id, label, version, capabilities)


def token_digest(headers: list[str]) -> str:
    if len(headers) != 1:
        raise Fault(401, "UNAUTHENTICATED")
    match = re.fullmatch(r"(?i:Bearer) ([0-9a-f]{64})", headers[0])
    if not match:
        raise Fault(401, "UNAUTHENTICATED")
    return hashlib.sha256(match[1].encode("ascii")).hexdigest()


def identify(db: Database, digest: str) -> UUID:
    _lock(db)
    row = db.execute(
        """
        SELECT subject_id FROM local_identity
        WHERE token_hash=%s AND valid_until>clock_timestamp()
    """,
        (digest,),
    ).fetchone()
    if not row:
        raise Fault(401, "UNAUTHENTICATED")
    subject_id: UUID = row[0]
    return subject_id


def authenticate(db: Database, digest: str, project_id: str) -> Principal:
    return current(db, identify(db, digest), project_id)


def projects(db: Database, digest: str) -> list[dict[str, str]]:
    subject = identify(db, digest)
    rows = db.execute(
        """
        SELECT DISTINCT p.id,k.body->'config'->>'display_name'
        FROM project p JOIN membership m ON p.id=m.project_id
        JOIN app_role r ON r.id=m.role_id AND r.project_id=p.id
        JOIN role_scope rs ON rs.role_id=r.id AND rs.project_id=p.id
        LEFT JOIN snapshot s ON s.id=p.active_snapshot_id AND s.project_id=p.id
        JOIN package k ON k.project_id=p.id AND k.version=coalesce(s.package_version,p.draft_version)
        WHERE m.subject_id=%s AND 'review'=ANY(r.capabilities)
        ORDER BY p.id
    """,
        (subject,),
    ).fetchall()
    return [{"project_id": pid, "display_name": name} for pid, name in rows]
