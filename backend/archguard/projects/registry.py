"""Resolve a pinned package. Only registration can write package contents."""

from uuid import UUID

from archguard.ingest.database import Database

from .package import Project


class Unregistered(ValueError):
    pass


def read(
    db: Database, project_id: str, *, draft: bool = False, snapshot: UUID | None = None
) -> Project:
    if draft and snapshot is not None:
        raise ValueError("AMBIGUOUS_VERSION")
    row = db.execute(
        """
        SELECT k.body,k.version
        FROM project p
        LEFT JOIN snapshot s ON s.project_id=p.id AND s.id=coalesce(%s::uuid,p.active_snapshot_id)
        JOIN package k ON k.project_id=p.id
             AND k.version=CASE WHEN %s THEN p.draft_version ELSE s.package_version END
        WHERE p.id=%s
    """,
        (snapshot, draft, project_id),
    ).fetchone()
    if not row:
        raise Unregistered("NO_PACKAGE")
    project = Project(**row[0])
    if project.project_id != project_id or project.version != row[1]:
        raise Unregistered("INVALID_PACKAGE")
    return project


def collections(db: Database, project_id: str) -> dict[str, str]:
    return dict(
        db.execute(
            "SELECT label,collection_name FROM scope WHERE project_id=%s", (project_id,)
        ).fetchall()
    )
