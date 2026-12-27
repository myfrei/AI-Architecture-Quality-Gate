"""PostgreSQL owns the published head and the immutable approval payload."""

from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from .batch import Rejected, make_batch, validate
from .models import digest

Database = psycopg.Connection[tuple[Any, ...]]


def connect(role: str, *, queue_writer: bool = False) -> Database:
    if role not in {"api", "ingest", "agent"}:
        raise ValueError("Invalid role")
    return psycopg.connect(
        host="postgres",
        dbname="archguard",
        user="archguard_" + role,
        password=Path("/run/secrets/pg_" + role).read_text().strip(),
        autocommit=True,
        connect_timeout=5,
        options="-c search_path=archguard,pg_catalog -c statement_timeout=30000 -c lock_timeout=5000"
        + (" -c default_transaction_read_only=on" if role == "agent" and not queue_writer else ""),
    )


def curator(db: Database, project_id: str, subject: UUID | None = None) -> UUID:
    rows = db.execute(
        """
        SELECT m.subject_id FROM membership m
        JOIN app_role r ON r.id=m.role_id
        JOIN role_scope rs ON rs.role_id=r.id
        JOIN scope s ON s.id=rs.scope_id
        WHERE m.project_id=%s AND (%s::uuid IS NULL OR m.subject_id=%s) AND r.name='local_curator'
          AND 'publish'=ANY(r.capabilities) AND s.label IN ('TEAM','FULL')
        GROUP BY m.subject_id HAVING count(DISTINCT s.label)=2
    """,
        (project_id, subject, subject),
    ).fetchall()
    if len(rows) != 1:
        raise Rejected("PUBLISH_NOT_AUTHORIZED")
    return UUID(str(rows[0][0]))


def scopes(db: Database, project_id: str) -> dict[str, UUID]:
    return dict(
        db.execute("SELECT label,id FROM scope WHERE project_id=%s", (project_id,)).fetchall()
    )


def documents(
    db: Database, batch: dict[str, Any], project_id: str, *, create: bool = False
) -> dict[str, UUID]:
    labels = scopes(db, project_id)
    ids = {}
    for key, doc in batch["documents"].items():
        args = (
            project_id,
            labels[doc["scope"]],
            key,
            doc["revision"],
            doc["sha256"],
            doc["sha256"],
        )
        if create:
            db.execute(
                """
                INSERT INTO document (project_id,scope_id,doc_key,revision,sha256,object_key,status)
                VALUES (%s,%s,%s,%s,%s,%s,'PENDING')
                ON CONFLICT (project_id,scope_id,doc_key,revision) DO NOTHING
            """,
                args,
            )
        row = db.execute(
            """
            SELECT id FROM document WHERE project_id=%s AND scope_id=%s AND doc_key=%s
            AND revision=%s AND sha256=%s AND object_key=%s AND status='PENDING'
        """,
            args,
        ).fetchone()
        if row is None:
            raise Rejected("DOCUMENT_REVISION_CONFLICT")
        ids[key] = row[0]
    return ids


def protect_objects(db: Database) -> None:
    """Hold until the SQL references for the files become visible to other sessions."""
    db.execute("SELECT pg_advisory_xact_lock_shared(hashtextextended('archguard.objects',0))")


def register(project_id: str, entries: list[dict[str, Any]]) -> dict[str, Any]:
    from archguard.projects.registry import read

    with connect("api") as db, db.transaction():
        project = read(db, project_id, draft=True)
        protect_objects(db)
        batch = make_batch(entries, project)
        validate(batch, project)
        batch_id = digest(batch)
        documents(db, batch, project_id, create=True)
        db.execute(
            """
            INSERT INTO ingest_batch (project_id,id,manifest) VALUES (%s,%s,%s)
            ON CONFLICT DO NOTHING
        """,
            (project_id, batch_id, Jsonb(batch)),
        )
        load_batch(db, batch_id, project_id)
    return {"batch": batch_id, **batch}


def load_batch(db: Database, batch_id: str, project_id: str) -> dict[str, Any]:
    row = db.execute(
        "SELECT manifest FROM ingest_batch WHERE project_id=%s AND id=%s", (project_id, batch_id)
    ).fetchone()
    if row is None or digest(row[0]) != batch_id:
        raise Rejected("UNKNOWN_BATCH")
    return dict(row[0])


def head(db: Database, project_id: str) -> dict[str, Any]:
    row = db.execute(
        """
        SELECT p.active_snapshot_id,s.batch_id FROM project p
        LEFT JOIN snapshot s ON s.id=p.active_snapshot_id AND s.status='ACTIVE' WHERE p.id=%s
    """,
        (project_id,),
    ).fetchone()
    if row is None:
        raise Rejected("MISSING_PROJECT")
    views = db.execute(
        """
        SELECT s.label,sp.projection_id,count(c.id) FROM snapshot_projection sp
        JOIN scope s ON s.id=sp.scope_id LEFT JOIN chunk c ON c.projection_id=sp.projection_id
        WHERE sp.snapshot_id=%s GROUP BY s.label, sp.projection_id
    """,
        (row[0],),
    ).fetchall()
    return {
        "snapshot": str(row[0]) if row[0] else None,
        "batch": row[1],
        "projections": {label: {"id": str(pid), "chunks": count} for label, pid, count in views},
    }
