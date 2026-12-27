"""Curator-owned drafts and atomic reservations for the background publisher."""

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from archguard.ingest.batch import Rejected, manifest, prepare_document, validate
from archguard.ingest.config import MAX_FACTS, MODEL_VERSION, ROUTE_SOURCES
from archguard.ingest.database import Database, documents, load_batch, protect_objects, scopes
from archguard.ingest.models import digest
from archguard.projects.package import EXTRACTORS, Project
from archguard.projects.registry import read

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
        WHERE i.id=%s AND i.subject_id=%s AND i.acl_epoch=%s AND i.project_id=%s
          AND d.status='PENDING'
    """,
        (import_id, actor.subject_id, actor.epoch, actor.project_id),
    ).fetchone()
    if not doc:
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
    project = read(db, actor.project_id, draft=True)
    source = project.sources.get(key)
    if not source or source["scope"] != scope or project.hashes[key] != extracted.get("sha256"):
        raise Fault(422, "INVALID_INPUT")
    try:
        doc = prepare_document(
            EXTRACTORS[source["extractor"]],
            revision,
            raw,
            extracted,
            scope=scope,
            before_store=lambda: protect_objects(db),
        )
        if any(len(row["fact"]["text"]) > 512 for row in doc["rows"]):
            raise Fault(422, "INVALID_INPUT")
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError) as exc:
        raise Fault(422, "INVALID_INPUT") from exc
    try:
        document_id = documents(db, {"documents": {key: doc}}, actor.project_id, create=True)[key]
    except Rejected as exc:
        raise Fault(409, "CONFLICT") from exc
    row = db.execute(
        """
        INSERT INTO api_import(project_id,subject_id,acl_epoch,scope_id,document_id,warnings)
        VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING id
    """,
        (
            actor.project_id,
            actor.subject_id,
            actor.epoch,
            scopes(db, actor.project_id)[scope],
            document_id,
            doc["warnings"],
        ),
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
            WHERE project_id=%s AND subject_id=%s AND acl_epoch=%s AND document_id=%s
        """,
            (actor.project_id, actor.subject_id, actor.epoch, document_id),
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
        WHERE c.evidence_id=%s AND i.subject_id=%s AND i.acl_epoch=%s AND i.project_id=%s
    """,
        (evidence_id, actor.subject_id, actor.epoch, actor.project_id),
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


def _approved(project: Project, drafts: list[Draft], approved: set[UUID]) -> dict[str, Any]:
    docs = {d.key: d.document for d in drafts}
    if len(docs) != len(drafts) or docs.keys() != project.sources.keys():
        raise Fault(422, "INVALID_INPUT")
    if approved != {UUID(c["id"]) for d in drafts for c in d.candidates}:
        raise Fault(422, "INVALID_INPUT")
    for role in ROUTE_SOURCES & project.roles.keys():
        key = project.roles[role]
        docs[key] = {**docs[key], "complete": True}
    batch = manifest(project, docs)
    try:
        validate(batch, project)
    except Rejected as exc:
        raise Fault(422, "INVALID_INPUT") from exc
    return batch


def get_snapshot(db: Database, actor: Principal, snapshot_id: UUID) -> dict[str, Any]:
    _require(actor, "publish")
    row = db.execute(
        """
        SELECT status FROM snapshot WHERE id=%s AND project_id=%s AND confirmed_by=%s
          AND (publication_epoch IS NULL OR publication_epoch=%s)
    """,
        (snapshot_id, actor.project_id, actor.subject_id, actor.epoch),
    ).fetchone()
    if not row:
        raise Fault(404, "NOT_FOUND")
    return {"snapshot_id": str(snapshot_id), "status": row[0]}


def snapshot(db: Database, actor: Principal, body: dict[str, Any]) -> dict[str, Any]:
    _require(actor, "publish")
    if body.keys() != {"project_id", "previous_id", "imports", "approved", "ruleset"}:
        raise Fault(422, "INVALID_INPUT")
    if body["project_id"] != actor.project_id:
        raise Fault(404, "NOT_FOUND")
    previous = _uuid(body["previous_id"]) if body["previous_id"] is not None else None
    project = read(db, actor.project_id, draft=True)
    if body["ruleset"] != project.version:
        raise Fault(409, "STALE")
    approvals = _ids(body["approved"], MAX_FACTS)
    imports = _ids(body["imports"], len(project.sources))
    if len(imports) != len(project.sources):
        raise Fault(422, "INVALID_INPUT")
    drafts = [_draft(db, actor, i) for i in sorted(imports)]
    batch = _approved(project, drafts, approvals)
    batch_id = digest(batch)
    # Share the CLI publisher's lock only for the short compare-and-enqueue step.
    locked = db.execute(
        "SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0))", (actor.project_id + ".publish",)
    ).fetchone()
    existing = db.execute(
        """
        SELECT id,status FROM snapshot WHERE project_id=%s AND batch_id=%s AND confirmed_by=%s
          AND (publication_epoch IS NULL OR publication_epoch=%s) AND status IN ('ACTIVE','BUILDING')
          AND (previous_id IS NOT DISTINCT FROM %s OR (status='ACTIVE' AND id=%s))
        ORDER BY status LIMIT 1
    """,
        (actor.project_id, batch_id, actor.subject_id, actor.epoch, previous, previous),
    ).fetchone()
    if existing:
        return {"snapshot_id": str(existing[0]), "status": existing[1]}
    if not locked or not locked[0]:
        raise Fault(409, "CONFLICT")
    active = db.execute(
        "SELECT active_snapshot_id FROM project WHERE id=%s AND draft_version=%s",
        (actor.project_id, project.version),
    ).fetchone()
    if not active or active[0] != previous:
        raise Fault(409, "STALE")
    db.execute(
        """
        INSERT INTO ingest_batch(project_id,id,manifest) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING
    """,
        (actor.project_id, batch_id, Jsonb(batch)),
    )
    load_batch(db, batch_id, actor.project_id)
    row = db.execute(
        """
        INSERT INTO snapshot(project_id,previous_id,manifest_hash,rule_hash,model_version,
                             batch_id,confirmed_by,publication_epoch,package_version)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING id
    """,
        (
            actor.project_id,
            previous,
            batch_id,
            project.rules_sha,
            MODEL_VERSION,
            batch_id,
            actor.subject_id,
            actor.epoch,
            project.version,
        ),
    ).fetchone()
    if not row:
        raise Fault(409, "CONFLICT")
    return {"snapshot_id": str(row[0]), "status": "BUILDING"}
