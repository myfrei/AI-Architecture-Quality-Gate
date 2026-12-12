"""Build immutable indexes first. Only the final SQL transaction changes visibility."""

import hashlib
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
    db: Database, snapshot: UUID, previous: str | None, actor: UUID, views: list[Projection]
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


def publish(batch_id: str, previous: str | None) -> dict[str, Any]:
    # The session lock covers both remote indexes. Closing the connection always releases it.
    with connect("ingest") as db:
        lock = db.execute(
            "SELECT pg_try_advisory_lock(hashtextextended('quiz.publish',0))"
        ).fetchone()
        if not lock or not lock[0]:
            raise Rejected("PUBLISH_BUSY")
        actor = curator(db)
        batch = load_batch(db, batch_id)
        validate(batch, policy())
        ids = documents(db, batch)
        current = head(db)
        if current["batch"] == batch_id:
            return current
        if current["snapshot"] != previous:
            raise Rejected("STALE_SNAPSHOT")
        snapshot = uuid4()
        with db.transaction():
            # No other cooperating publisher can own a BUILDING snapshot under this lock.
            db.execute(
                "UPDATE snapshot SET status='FAILED' WHERE project_id='quiz' AND status='BUILDING' AND batch_id IS NOT NULL"
            )
            db.execute(
                """
                INSERT INTO snapshot(id,project_id,previous_id,manifest_hash,rule_hash,model_version,
                                     batch_id,confirmed_by)
                VALUES (%s,'quiz',%s,%s,%s,%s,%s,%s)
            """,
                (
                    snapshot,
                    previous,
                    batch_id,
                    digest(batch["policy"]),
                    MODEL_VERSION,
                    batch_id,
                    actor,
                ),
            )
        try:
            views = build(db, batch, ids)
            activate(db, snapshot, previous, actor, views)
        except Exception:
            db.execute(
                "UPDATE snapshot SET status='FAILED' WHERE id=%s AND status='BUILDING'", (snapshot,)
            )
            raise
        return head(db)
