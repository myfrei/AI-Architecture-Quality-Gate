"""Build immutable indexes first. Only the final SQL transaction changes visibility."""

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4, uuid5

from psycopg.types.json import Jsonb

from archguard.projects.package import EXTRACTORS, Project
from archguard.projects.registry import collections, read

from .batch import Rejected, candidate, projection_manifest, validate
from .config import MODEL_VERSION, SOURCES
from .database import Database, connect, curator, documents, head, load_batch, scopes
from .embeddings import Encoder
from .indexes import publish_indexes
from .models import Record


@dataclass
class Projection:
    id: UUID
    scope_id: UUID
    revision: str
    exists: bool
    rows: list[tuple[Record, str]]


def build(
    db: Database, batch: dict[str, Any], ids: dict[str, UUID], project: Project, snapshot: UUID
) -> list[Projection]:
    encoder = Encoder()
    vectors: dict[str, list[float]] = {}
    project_id = project.project_id
    labels = scopes(db, project_id)
    names = collections(db, project_id)
    # An upgraded deployment may use the previous projection hash algorithm.
    # Preserve the actual pointer if the newly computed visible inputs are identical.
    prior_rows = db.execute(
        """
        SELECT sc.label,pr.revision,s.id,b.manifest
        FROM project p JOIN snapshot s ON s.id=p.active_snapshot_id
        JOIN ingest_batch b ON b.project_id=p.id AND b.id=s.batch_id
        JOIN snapshot_projection sp ON sp.snapshot_id=s.id AND sp.project_id=p.id
        JOIN projection pr ON pr.id=sp.projection_id
        JOIN scope sc ON sc.id=sp.scope_id
        WHERE p.id=%s
    """,
        (project_id,),
    ).fetchall()
    reusable = {}
    if prior_rows:
        old = read(db, project_id, snapshot=prior_rows[0][2])
        reusable = {
            label: (projection_manifest(data, label, old)[0], rev)
            for label, rev, _, data in prior_rows
        }
    views = []
    for label in ("TEAM", "FULL"):
        revision, docs = projection_manifest(batch, label, project)
        if label in reusable and reusable[label][0] == revision:
            revision = reusable[label][1]
        scope = labels[label]
        prior = db.execute(
            """
            SELECT pr.id, pr.manifest_hash, ev.state FROM projection pr
            LEFT JOIN index_eviction ev ON ev.projection_id=pr.id
            WHERE pr.project_id=%s AND pr.scope_id=%s AND pr.revision=%s
        """,
            (project_id, scope, revision),
        ).fetchone()
        if prior and prior[1] != revision:
            raise Rejected("PROJECTION_HASH_MISMATCH")
        pid = prior[0] if prior else uuid4()
        view = Projection(pid, scope, revision, prior is not None, [])
        for key, doc in docs.items():
            for n, row in enumerate(doc["rows"]):
                fact = candidate(row["fact"], EXTRACTORS[project.sources[key]["extractor"]])
                if fact.text not in vectors:
                    vectors[fact.text] = encoder.passage(fact.text)
                record = Record(
                    str(uuid5(pid, f"chunk/{key}/{n}")),
                    str(uuid5(pid, f"fact/{key}/{n}")),
                    str(ids[key]),
                    fact,
                    vectors[fact.text],
                )
                view.rows.append((record, row["crop_hash"]))
        # Autocommit before external I/O. Only activate() clears these markers.
        if not prior:
            db.execute(
                """
                INSERT INTO index_stage(projection_id,project_id,scope_id,snapshot_id)
                VALUES (%s,%s,%s,%s)
            """,
                (pid, project_id, scope, snapshot),
            )
        elif prior[2] == "PURGING":
            raise Rejected("INCOMPLETE_INDEX_CLEANUP")
        elif prior[2]:
            db.execute("UPDATE index_eviction SET state='RESTORING' WHERE projection_id=%s", (pid,))
        publish_indexes(
            project_id,
            names[label],
            label,
            str(scope),
            str(pid),
            [r for r, _ in view.rows],
            allowed={
                str(ids[key]): SOURCES[EXTRACTORS[s["extractor"]]][1]
                for key, s in project.visible(label).items()
            },
            verify_only=bool(prior and prior[2] is None),
        )
        views.append(view)
    return views


def persist(db: Database, view: Projection, actor: UUID, project_id: str) -> None:
    if not view.exists:
        db.execute(
            """
            INSERT INTO projection(id,project_id,scope_id,revision,manifest_hash)
            VALUES (%s,%s,%s,%s,%s)
        """,
            (view.id, project_id, view.scope_id, view.revision, view.revision),
        )
    expected = {}
    for record, crop in view.rows:
        fact = record.candidate
        text_hash = hashlib.sha256(fact.text.encode()).hexdigest()
        cells = [list(cell) for cell in fact.cells]
        expected[record.chunk_id] = (
            record.assertion_id,
            record.document_id,
            fact.page,
            list(fact.bbox),
            text_hash,
            crop,
            fact.text,
            cells,
            fact.subject,
            fact.predicate,
            fact.object,
            fact.qualifier,
        )
        if view.exists:
            continue
        db.execute(
            """
            INSERT INTO chunk(id,project_id,scope_id,projection_id,document_id,page,bbox,text_hash,
                              crop_hash,extracted_text,cell_boxes)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        """,
            (
                record.chunk_id,
                project_id,
                view.scope_id,
                view.id,
                record.document_id,
                fact.page,
                list(fact.bbox),
                text_hash,
                crop,
                fact.text,
                Jsonb(cells),
            ),
        )
        db.execute(
            """
            INSERT INTO assertion(id,projection_id,subject,predicate,object,qualifier,state,confirmed_by)
            VALUES (%s,%s,%s,%s,%s,%s,'APPROVED',%s)
        """,
            (
                record.assertion_id,
                view.id,
                fact.subject,
                fact.predicate,
                fact.object,
                fact.qualifier,
                actor,
            ),
        )
        db.execute(
            "INSERT INTO evidence(projection_id,assertion_id,chunk_id) VALUES (%s,%s,%s)",
            (view.id, record.assertion_id, record.chunk_id),
        )
    # Also validate reused SQL rows. A revoked assertion cannot silently regain approval.
    actual = db.execute(
        """
        SELECT c.id::text,a.id::text,c.document_id::text,c.page,c.bbox,c.text_hash,c.crop_hash,
               c.extracted_text,c.cell_boxes,a.subject,a.predicate,a.object,a.qualifier
        FROM chunk c JOIN evidence e ON c.id=e.chunk_id JOIN assertion a ON a.id=e.assertion_id
        WHERE c.projection_id=%s AND a.state='APPROVED' FOR SHARE OF a
    """,
        (view.id,),
    ).fetchall()
    counts = db.execute(
        """
        SELECT (SELECT count(*) FROM chunk WHERE projection_id=%s),
               (SELECT count(*) FROM assertion WHERE projection_id=%s),
               (SELECT count(*) FROM evidence WHERE projection_id=%s)
        """,
        (view.id, view.id, view.id),
    ).fetchone()
    if (
        counts != (len(expected),) * 3
        or len(actual) != len(expected)
        or {r[0]: r[1:] for r in actual} != expected
    ):
        raise Rejected("PROJECTION_EVIDENCE_MISMATCH")


def activate(
    db: Database,
    snapshot: UUID,
    previous: str | None,
    actor: UUID,
    views: list[Projection],
    project: Project,
    authorize: Callable[[Database], None] | None = None,
) -> None:
    with db.transaction():
        project_id = project.project_id
        if curator(db, project_id, actor) != actor or len(views) != 2:
            raise Rejected("PUBLISH_NOT_AUTHORIZED")
        for view in views:
            persist(db, view, actor, project_id)
            if view.exists:
                db.execute(
                    "DELETE FROM index_eviction WHERE projection_id=%s AND state='RESTORING'",
                    (view.id,),
                )
            else:
                db.execute(
                    "DELETE FROM index_stage WHERE projection_id=%s AND snapshot_id=%s",
                    (view.id, snapshot),
                )
            db.execute(
                """
                INSERT INTO snapshot_projection(project_id,snapshot_id,scope_id,projection_id)
                VALUES (%s,%s,%s,%s)
            """,
                (project_id, snapshot, view.scope_id, view.id),
            )
        if authorize is not None:
            authorize(db)
        if previous:
            db.execute(
                """UPDATE snapshot SET status='RETIRED', retired_at=clock_timestamp()
                   WHERE id=%s AND status='ACTIVE'""",
                (previous,),
            )
        changed = db.execute(
            "UPDATE snapshot SET status='ACTIVE' WHERE id=%s AND status='BUILDING'", (snapshot,)
        )
        switched = db.execute(
            """
            UPDATE project SET active_snapshot_id=%s
            WHERE id=%s AND draft_version=%s AND active_snapshot_id IS NOT DISTINCT FROM %s
        """,
            (snapshot, project_id, project.version, previous),
        )
        if changed.rowcount != 1 or switched.rowcount != 1:
            raise Rejected("STALE_SNAPSHOT")
        db.execute(
            """
            INSERT INTO audit_event(project_id,actor_ref,action) VALUES (%s,%s,'snapshot.publish')
        """,
            (project_id, actor),
        )


def _claim(
    db: Database, project_id: str, pending: UUID, batch_id: str, previous: str | None
) -> tuple[Any, ...]:
    # The session lock dies with the worker. A replacement builds fresh index
    # identities for the reserved snapshot without adopting partial writes.
    row = db.execute(
        """
        UPDATE snapshot SET publish_attempt=publish_attempt+1
        WHERE project_id=%s AND id=%s AND publication_epoch IS NOT NULL
          AND status='BUILDING' AND publish_attempt<2 AND batch_id=%s
          AND previous_id IS NOT DISTINCT FROM %s
        RETURNING confirmed_by,rule_hash,model_version,manifest_hash
    """,
        (project_id, pending, batch_id, previous),
    ).fetchone()
    if row is None:
        db.execute(
            """
            UPDATE snapshot SET status='FAILED'
            WHERE project_id=%s AND id=%s AND status='BUILDING' AND publish_attempt=2
        """,
            (
                project_id,
                pending,
            ),
        )
        raise Rejected("STALE_SNAPSHOT")
    return row


def _reserve_cli(
    db: Database, batch_id: str, previous: str | None, rule_hash: str, actor: UUID, project: Project
) -> UUID:
    project_id = project.project_id
    if db.execute(
        """
        SELECT 1 FROM snapshot WHERE project_id=%s AND status='BUILDING'
            AND publication_epoch IS NOT NULL
    """,
        (project_id,),
    ).fetchone():
        raise Rejected("PUBLISH_BUSY")
    snapshot = uuid4()
    with db.transaction():
        # Only abandoned CLI attempts can be retired under this lock.
        db.execute(
            """
            UPDATE snapshot SET status='FAILED'
            WHERE project_id=%s AND status='BUILDING'
              AND batch_id IS NOT NULL AND publication_epoch IS NULL
        """,
            (project_id,),
        )
        db.execute(
            """
            INSERT INTO snapshot(id,project_id,previous_id,manifest_hash,rule_hash,model_version,
                                 batch_id,confirmed_by,package_version)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
        """,
            (
                snapshot,
                project_id,
                previous,
                batch_id,
                rule_hash,
                MODEL_VERSION,
                batch_id,
                actor,
                project.version,
            ),
        )
    return snapshot


def publish(
    project_id: str,
    batch_id: str,
    previous: str | None,
    *,
    pending: UUID | None = None,
    authorize: Callable[[Database], None] | None = None,
) -> dict[str, Any]:
    # The session lock covers both remote indexes. Closing the connection always releases it.
    with connect("ingest") as db:
        lock = db.execute(
            "SELECT pg_try_advisory_lock(hashtextextended(%s,0))", (project_id + ".publish",)
        ).fetchone()
        if not lock or not lock[0]:
            raise Rejected("PUBLISH_BUSY")
        if pending is not None and authorize is None:
            raise Rejected("PUBLISH_NOT_AUTHORIZED")
        reserved = _claim(db, project_id, pending, batch_id, previous) if pending else None
        snapshot = pending
        try:
            if authorize is not None:
                authorize(db)
            project = read(db, project_id, draft=True)
            actor = curator(db, project_id, reserved[0] if reserved else None)
            batch = load_batch(db, batch_id, project_id)
            rule_hash = project.rules_sha
            if reserved and reserved != (actor, rule_hash, MODEL_VERSION, batch_id):
                raise Rejected("STALE_BATCH")
            validate(batch, project)
            ids = documents(db, batch, project_id)
            current = head(db, project_id)
            if snapshot is None and current["batch"] == batch_id:
                return current
            if current["snapshot"] != previous:
                raise Rejected("STALE_SNAPSHOT")
            if snapshot is None:
                snapshot = _reserve_cli(db, batch_id, previous, rule_hash, actor, project)
            views = build(db, batch, ids, project, snapshot)
            activate(db, snapshot, previous, actor, views, project, authorize)
        except Exception:
            if snapshot is not None:
                db.execute(
                    "UPDATE snapshot SET status='FAILED' WHERE project_id=%s AND id=%s AND status='BUILDING'",
                    (
                        project_id,
                        snapshot,
                    ),
                )
            raise
        return head(db, project_id)
