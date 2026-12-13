"""Build immutable indexes first. Only the final SQL transaction changes visibility."""

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4, uuid5

from psycopg.types.json import Jsonb

from .batch import Rejected, candidate, policy, projection_manifest, validate
from .config import MODEL_VERSION
from .database import Database, connect, curator, documents, head, load_batch, scopes
from .embeddings import Encoder
from .indexes import publish_indexes
from .models import Record, digest


@dataclass
class Projection:
    id: UUID
    scope_id: UUID
    revision: str
    exists: bool
    rows: list[tuple[Record, str]]


def build(db: Database, batch: dict[str, Any], ids: dict[str, UUID]) -> list[Projection]:
    encoder = Encoder()
    vectors: dict[str, list[float]] = {}
    labels = scopes(db)
    views = []
    for label in ("TEAM", "FULL"):
        revision, docs = projection_manifest(batch, label)
        scope = labels[label]
        prior = db.execute(
            """
            SELECT id,manifest_hash FROM projection
            WHERE project_id='quiz' AND scope_id=%s AND revision=%s
        """,
            (scope, revision),
        ).fetchone()
        if prior and prior[1] != revision:
            raise Rejected("PROJECTION_HASH_MISMATCH")
        pid = prior[0] if prior else uuid4()
        view = Projection(pid, scope, revision, prior is not None, [])
        for key, doc in docs.items():
            for n, row in enumerate(doc["rows"]):
                fact = candidate(row["fact"], key)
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
        publish_indexes(
            label, str(scope), str(pid), [r for r, _ in view.rows], verify_only=view.exists
        )
        views.append(view)
    return views


def persist(db: Database, view: Projection, actor: UUID) -> None:
    if not view.exists:
        db.execute(
            """
            INSERT INTO projection(id,project_id,scope_id,revision,manifest_hash)
            VALUES (%s,'quiz',%s,%s,%s)
        """,
            (view.id, view.scope_id, view.revision, view.revision),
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
            VALUES (%s,'quiz',%s,%s,%s,%s,%s,%s,%s,%s,%s)
        """,
            (
                record.chunk_id,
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
    authorize: Callable[[Database], None] | None = None,
) -> None:
    with db.transaction():
        if curator(db) != actor or len(views) != 2:
            raise Rejected("PUBLISH_NOT_AUTHORIZED")
        for view in views:
            persist(db, view, actor)
            db.execute(
                """
                INSERT INTO snapshot_projection(project_id,snapshot_id,scope_id,projection_id)
                VALUES ('quiz',%s,%s,%s)
            """,
                (snapshot, view.scope_id, view.id),
            )
        if authorize is not None:
            authorize(db)
        if previous:
            db.execute(
                "UPDATE snapshot SET status='RETIRED' WHERE id=%s AND status='ACTIVE'", (previous,)
            )
        changed = db.execute(
            "UPDATE snapshot SET status='ACTIVE' WHERE id=%s AND status='BUILDING'", (snapshot,)
        )
        switched = db.execute(
            """
            UPDATE project SET active_snapshot_id=%s
            WHERE id='quiz' AND active_snapshot_id IS NOT DISTINCT FROM %s
        """,
            (snapshot, previous),
        )
        if changed.rowcount != 1 or switched.rowcount != 1:
            raise Rejected("STALE_SNAPSHOT")
        db.execute(
            """
            INSERT INTO audit_event(project_id,actor_ref,action) VALUES ('quiz',%s,'snapshot.publish')
        """,
            (actor,),
        )


def _claim(db: Database, pending: UUID, batch_id: str, previous: str | None) -> tuple[Any, ...]:
    # The session lock dies with the worker. A replacement builds fresh index
    # identities for the reserved snapshot without adopting partial writes.
    row = db.execute(
        """
        UPDATE snapshot SET publish_attempt=publish_attempt+1
        WHERE project_id='quiz' AND id=%s AND publication_epoch IS NOT NULL
          AND status='BUILDING' AND publish_attempt<2 AND batch_id=%s
          AND previous_id IS NOT DISTINCT FROM %s
        RETURNING confirmed_by,rule_hash,model_version,manifest_hash
    """,
        (pending, batch_id, previous),
    ).fetchone()
    if row is None:
        db.execute(
            """
            UPDATE snapshot SET status='FAILED'
            WHERE id=%s AND status='BUILDING' AND publish_attempt=2
        """,
            (pending,),
        )
        raise Rejected("STALE_SNAPSHOT")
    return row


def _reserve_cli(
    db: Database, batch_id: str, previous: str | None, rule_hash: str, actor: UUID
) -> UUID:
    if db.execute("""
        SELECT 1 FROM snapshot WHERE project_id='quiz' AND status='BUILDING'
            AND publication_epoch IS NOT NULL
    """).fetchone():
        raise Rejected("PUBLISH_BUSY")
    snapshot = uuid4()
    with db.transaction():
        # Only abandoned CLI attempts can be retired under this lock.
        db.execute("""
            UPDATE snapshot SET status='FAILED'
            WHERE project_id='quiz' AND status='BUILDING'
              AND batch_id IS NOT NULL AND publication_epoch IS NULL
        """)
        db.execute(
            """
            INSERT INTO snapshot(id,project_id,previous_id,manifest_hash,rule_hash,model_version,
                                 batch_id,confirmed_by)
            VALUES (%s,'quiz',%s,%s,%s,%s,%s,%s)
        """,
            (snapshot, previous, batch_id, rule_hash, MODEL_VERSION, batch_id, actor),
        )
    return snapshot


def publish(
    batch_id: str,
    previous: str | None,
    *,
    pending: UUID | None = None,
    authorize: Callable[[Database], None] | None = None,
) -> dict[str, Any]:
    # The session lock covers both remote indexes. Closing the connection always releases it.
    with connect("ingest") as db:
        lock = db.execute(
            "SELECT pg_try_advisory_lock(hashtextextended('quiz.publish',0))"
        ).fetchone()
        if not lock or not lock[0]:
            raise Rejected("PUBLISH_BUSY")
        if pending is not None and authorize is None:
            raise Rejected("PUBLISH_NOT_AUTHORIZED")
        reserved = _claim(db, pending, batch_id, previous) if pending else None
        snapshot = pending
        try:
            if authorize is not None:
                authorize(db)
            actor = curator(db)
            batch = load_batch(db, batch_id)
            rule_hash = digest(batch["policy"])
            if reserved and reserved != (actor, rule_hash, MODEL_VERSION, batch_id):
                raise Rejected("STALE_BATCH")
            validate(batch, policy())
            ids = documents(db, batch)
            current = head(db)
            if snapshot is None and current["batch"] == batch_id:
                return current
            if current["snapshot"] != previous:
                raise Rejected("STALE_SNAPSHOT")
            if snapshot is None:
                snapshot = _reserve_cli(db, batch_id, previous, rule_hash, actor)
            views = build(db, batch, ids)
            activate(db, snapshot, previous, actor, views, authorize)
        except Exception:
            if snapshot is not None:
                db.execute(
                    "UPDATE snapshot SET status='FAILED' WHERE id=%s AND status='BUILDING'",
                    (snapshot,),
                )
            raise
        return head(db)
