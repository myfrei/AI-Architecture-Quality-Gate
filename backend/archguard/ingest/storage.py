"""Operator-only collection of derived indexes and unreferenced object files."""

import re
import stat
from pathlib import Path
from typing import Any, NamedTuple
from uuid import UUID

from archguard.projects.package import ID

from .batch import OBJECTS, Rejected, verify_object
from .database import Database, connect
from .indexes import purge_indexes
from .models import digest


class Index(NamedTuple):
    scope: UUID
    projection: UUID
    collection: str
    staged: bool


class File(NamedTuple):
    key: str
    inode: int
    modified: int
    size: int


def _indexes(db: Database, project: str, days: int) -> list[Index]:
    state = db.execute(
        """
        SELECT EXISTS(SELECT FROM snapshot WHERE project_id=p.id AND status='BUILDING')
        FROM project p WHERE id=%s
    """,
        (project,),
    ).fetchone()
    if not state or state[0]:
        raise Rejected("UNKNOWN_OR_BUILDING_PROJECT")
    rows = db.execute(
        """
        WITH candidates AS (
            SELECT c.scope_id, c.projection_id, false AS staged, c.retired_at AS since
            FROM collectible_projection c
            LEFT JOIN index_eviction e ON e.projection_id=c.projection_id
            WHERE c.project_id=%s AND e.state IS DISTINCT FROM 'COLD'
            UNION ALL
            SELECT t.scope_id, t.projection_id, true, t.started_at
            FROM index_stage t JOIN snapshot s ON s.id=t.snapshot_id
            WHERE t.project_id=%s AND s.status<>'BUILDING'
              AND NOT EXISTS (SELECT FROM projection pr WHERE pr.id=t.projection_id)
        )
        SELECT c.scope_id, c.projection_id, sc.collection_name, c.staged
        FROM candidates c JOIN scope sc ON sc.id=c.scope_id
        WHERE sc.project_id=%s AND since < statement_timestamp() - make_interval(days => %s)
        ORDER BY since, c.projection_id LIMIT 32
    """,
        (project, project, project, days),
    ).fetchall()
    return [Index(*row) for row in rows]


def _purge(db: Database, project: str, index: Index) -> None:
    args = (index.projection,)
    if not index.staged:
        # A crash during either remote operation must never mark an index as reusable.
        db.execute(
            """
            INSERT INTO index_eviction(projection_id, state) VALUES (%s, 'PURGING')
            ON CONFLICT (projection_id) DO UPDATE SET state='PURGING'
        """,
            args,
        )
    purge_indexes(project, index.collection, index.scope, index.projection)
    if index.staged:
        db.execute("DELETE FROM index_stage WHERE projection_id=%s", args)
    else:
        db.execute("UPDATE index_eviction SET state='COLD' WHERE projection_id=%s", args)


def _file(path: Path) -> File | None:
    attrs = path.lstat()
    if not stat.S_ISREG(attrs.st_mode) or attrs.st_nlink != 1:
        return None
    return File(path.name, attrs.st_ino, attrs.st_mtime_ns, attrs.st_size)


def _files(db: Database, days: int, root: Path) -> list[File]:
    cutoff = db.execute(
        """
        SELECT extract(epoch FROM statement_timestamp() - make_interval(days => %s))
    """,
        (days,),
    ).fetchone()
    if not cutoff:
        raise Rejected("MISSING_STORAGE_CUTOFF")
    roots = {r[0] for r in db.execute("SELECT key FROM object_root").fetchall()}
    plan: list[File] = []
    for path in sorted(root.iterdir()):
        if path.name in roots or not re.fullmatch(r"[a-f0-9]{64}", path.name):
            continue
        entry = _file(path)
        if entry and entry.modified < cutoff[0] * 1_000_000_000:
            verify_object(path.name, root)
            plan.append(entry)
            if len(plan) == 128:
                break
    return plan


def _sweep(db: Database, project: str | None, days: int, apply: str, root: Path) -> dict[str, Any]:
    lock = project + ".publish" if project else "archguard.objects"
    held = db.execute("SELECT pg_try_advisory_lock(hashtextextended(%s,0))", (lock,)).fetchone()
    if not held or not held[0]:
        raise Rejected("STORAGE_BUSY")
    indexes = _indexes(db, project, days) if project else []
    files = [] if project else _files(db, days, root)
    signature = digest([project, days, [list(map(str, row)) for row in indexes], files])
    if apply != "plan":
        if apply != signature:
            raise Rejected("STORAGE_PLAN_CHANGED")
        if project:
            for index in indexes:
                _purge(db, project, index)
        for file in files:
            path = root / file.key
            if _file(path) != file:
                raise Rejected("STORAGE_PLAN_CHANGED")
            path.unlink()
    return {
        "target": "indexes" if project else "shared_objects",
        "project_id": project,
        "retention_days": days,
        "retired": sum(not index.staged for index in indexes),
        "abandoned": sum(index.staged for index in indexes),
        "objects": len(files),
        "object_bytes": sum(file.size for file in files),
        "plan_sha256": signature,
        "applied": apply != "plan",
    }


def collect(project: str | None, days: int, apply: str) -> dict[str, Any]:
    if (
        (project is not None and not re.fullmatch(ID, project))
        or not 1 <= days <= 3650
        or (apply != "plan" and not re.fullmatch("[a-f0-9]{64}", apply))
    ):
        raise Rejected("INVALID_ARGUMENTS")
    with connect("ingest") as db:
        return _sweep(db, project, days, apply, OBJECTS)
