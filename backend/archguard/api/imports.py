"""Curator-owned drafts and atomic reservations for the background publisher."""

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from archguard.ingest.batch import Rejected, policy, prepare_document, validate
from archguard.ingest.config import MAX_FACTS, MODEL_VERSION, ROUTE_SOURCES, SOURCES
from archguard.ingest.database import Database, documents, load_batch, scopes
from archguard.ingest.models import digest

from .access import Fault, Principal


def _require(actor: Principal, capability: str) -> None:
    actor.require(capability)
    if actor.scope != "FULL":
        raise Fault(404, "NOT_FOUND")


@dataclass(frozen=True)
class Draft:
    id: UUID
    key: str
    document: dict[str, Any]
    candidates: list[dict[str, Any]]

    def public(self) -> dict[str, Any]:
        ready = self.candidates and not self.document["warnings"]
        return {
            "import_id": str(self.id),
            "status": "PENDING" if ready else "FAILED",
            "candidates": self.candidates,
        }


def _draft(db: Database, actor: Principal, import_id: UUID) -> Draft:
    _require(actor, "import")
    doc = db.execute(
        """
        SELECT d.doc_key,s.label,d.revision,d.sha256,i.warnings
        FROM api_import i JOIN document d ON d.id=i.document_id JOIN scope s ON s.id=i.scope_id
        WHERE i.id=%s AND i.subject_id=%s AND i.acl_epoch=%s AND i.project_id='quiz'
          AND d.status='PENDING'
    """,
        (import_id, actor.subject_id, actor.epoch),
    ).fetchone()
    if not doc or doc[0] not in SOURCES or SOURCES[doc[0]][0] != doc[1]:
        raise Fault(404, "NOT_FOUND")
    key, label, revision, sha, warnings = doc
    records = db.execute(
        """
        SELECT id,evidence_id,fact,crop_hash FROM import_candidate
        WHERE import_id=%s ORDER BY ordinal
    """,
        (import_id,),
    ).fetchall()
    rows = []
    candidates = []
    for cid, eid, fact, crop_hash in records:
        rows.append({"fact": fact, "crop_hash": crop_hash})
        source = {
            "id": str(eid),
            "document": key,
            "revision": revision,
            "page": fact["page"],
            "bbox": fact["bbox"],
        }
        candidates.append({"id": str(cid), "assertion": fact["text"], "source": source})
    document = {
        "rows": rows,
        "warnings": warnings,
        "scope": label,
        "revision": revision,
        "sha256": sha,
    }
    return Draft(import_id, key, document, candidates)


def submit(
    db: Database,
    actor: Principal,
    key: str,
    scope: str,
    revision: int,
    raw: bytes,
    extracted: dict[str, Any],
) -> dict[str, Any]:
    _require(actor, "import")
    if key not in SOURCES or SOURCES[key][0] != scope:
        raise Fault(422, "INVALID_INPUT")
    try:
        doc = prepare_document(key, revision, raw, extracted)
        if any(len(row["fact"]["text"]) > 512 for row in doc["rows"]):
            raise Fault(422, "INVALID_INPUT")
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError) as exc:
        raise Fault(422, "INVALID_INPUT") from exc
    try:
        document_id = documents(db, {"documents": {key: doc}}, create=True)[key]
    except Rejected as exc:
        raise Fault(409, "CONFLICT") from exc
    row = db.execute(
        """
        INSERT INTO api_import(project_id,subject_id,acl_epoch,scope_id,document_id,warnings)
        VALUES ('quiz',%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING id
    """,
        (actor.subject_id, actor.epoch, scopes(db)[scope], document_id, doc["warnings"]),
    ).fetchone()
    if row:
        for index, item in enumerate(doc["rows"]):
            db.execute(
                """
                INSERT INTO import_candidate(import_id,ordinal,fact,crop_hash) VALUES (%s,%s,%s,%s)
            """,
                (row[0], index, Jsonb(item["fact"]), item["crop_hash"]),
            )
    else:
        row = db.execute(
            """
            SELECT id FROM api_import
            WHERE project_id='quiz' AND subject_id=%s AND acl_epoch=%s AND document_id=%s
        """,
            (actor.subject_id, actor.epoch, document_id),
        ).fetchone()
        if not row:
            raise Fault(409, "CONFLICT")
    return get(db, actor, row[0])


def get(db: Database, actor: Principal, import_id: UUID) -> dict[str, Any]:
    return _draft(db, actor, import_id).public()


def evidence(db: Database, actor: Principal, evidence_id: UUID) -> str | None:
    if actor.scope != "FULL" or "import" not in actor.capabilities:
        return None
    row = db.execute(
        """
        SELECT c.crop_hash FROM import_candidate c JOIN api_import i ON c.import_id=i.id
        WHERE c.evidence_id=%s AND i.subject_id=%s AND i.acl_epoch=%s AND i.project_id='quiz'
    """,
        (evidence_id, actor.subject_id, actor.epoch),
    ).fetchone()
    return str(row[0]) if row else None


def _uuid(value: object) -> UUID:
    try:
        parsed = UUID(str(value))
    except ValueError as exc:
        raise Fault(422, "INVALID_INPUT") from exc
    if str(value).lower() != str(parsed):
        raise Fault(422, "INVALID_INPUT")
    return parsed


def _ids(values: object, limit: int) -> set[UUID]:
    if not isinstance(values, list) or not 1 <= len(values) <= limit:
        raise Fault(422, "INVALID_INPUT")
    ids = {_uuid(v) for v in values}
    if len(ids) != len(values):
        raise Fault(422, "INVALID_INPUT")
    return ids


def _approved(drafts: list[Draft], approved: set[UUID]) -> dict[str, Any]:
    docs = {d.key: d.document for d in drafts}
    if len(docs) != len(drafts) or docs.keys() != SOURCES.keys():
        raise Fault(422, "INVALID_INPUT")
    if approved != {UUID(c["id"]) for d in drafts for c in d.candidates}:
        raise Fault(422, "INVALID_INPUT")
    # quiz-v1 approval explicitly attests both complete route registries.
    for key in ROUTE_SOURCES:
        docs[key] = {**docs[key], "complete": True}
    rule = policy()
    batch = {"documents": docs, "policy": rule, "model": MODEL_VERSION}
    try:
        validate(batch, rule)
    except Rejected as exc:
        raise Fault(422, "INVALID_INPUT") from exc
    return batch


def get_snapshot(db: Database, actor: Principal, snapshot_id: UUID) -> dict[str, Any]:
    _require(actor, "publish")
    row = db.execute(
        """
        SELECT status FROM snapshot WHERE id=%s AND project_id='quiz' AND confirmed_by=%s
          AND (publication_epoch IS NULL OR publication_epoch=%s)
    """,
        (snapshot_id, actor.subject_id, actor.epoch),
    ).fetchone()
    if not row:
        raise Fault(404, "NOT_FOUND")
    return {"snapshot_id": str(snapshot_id), "status": row[0]}


def snapshot(db: Database, actor: Principal, body: dict[str, Any]) -> dict[str, Any]:
    _require(actor, "publish")
    if (
        body.keys() != {"project_id", "previous_id", "imports", "approved", "ruleset"}
        or body["ruleset"] != "quiz-v1"
    ):
        raise Fault(422, "INVALID_INPUT")
    if body["project_id"] != "quiz":
        raise Fault(404, "NOT_FOUND")
    previous = _uuid(body["previous_id"]) if body["previous_id"] is not None else None
    approvals = _ids(body["approved"], MAX_FACTS)
    imports = _ids(body["imports"], len(SOURCES))
    if len(imports) != len(SOURCES):
        raise Fault(422, "INVALID_INPUT")
    drafts = [_draft(db, actor, i) for i in sorted(imports)]
    batch = _approved(drafts, approvals)
    batch_id = digest(batch)
    # Share the CLI publisher's lock only for the short compare-and-enqueue step.
    locked = db.execute(
        "SELECT pg_try_advisory_xact_lock(hashtextextended('quiz.publish',0))"
    ).fetchone()
    existing = db.execute(
        """
        SELECT id,status FROM snapshot WHERE project_id='quiz' AND batch_id=%s AND confirmed_by=%s
          AND (publication_epoch IS NULL OR publication_epoch=%s) AND status IN ('ACTIVE','BUILDING')
          AND (previous_id IS NOT DISTINCT FROM %s OR (status='ACTIVE' AND id=%s))
        ORDER BY status LIMIT 1
    """,
        (batch_id, actor.subject_id, actor.epoch, previous, previous),
    ).fetchone()
    if existing:
        return {"snapshot_id": str(existing[0]), "status": existing[1]}
    if not locked or not locked[0]:
        raise Fault(409, "CONFLICT")
    active = db.execute("SELECT active_snapshot_id FROM project WHERE id='quiz'").fetchone()
    if not active or active[0] != previous:
        raise Fault(409, "STALE")
    db.execute(
        """
        INSERT INTO ingest_batch(project_id,id,manifest) VALUES ('quiz',%s,%s) ON CONFLICT DO NOTHING
    """,
        (batch_id, Jsonb(batch)),
    )
    load_batch(db, batch_id)
    row = db.execute(
        """
        INSERT INTO snapshot(project_id,previous_id,manifest_hash,rule_hash,model_version,
                             batch_id,confirmed_by,publication_epoch)
        VALUES ('quiz',%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING id
    """,
        (
            previous,
            batch_id,
            digest(batch["policy"]),
            MODEL_VERSION,
            batch_id,
            actor.subject_id,
            actor.epoch,
        ),
    ).fetchone()
    if not row:
        raise Fault(409, "CONFLICT")
    return {"snapshot_id": str(row[0]), "status": "BUILDING"}
