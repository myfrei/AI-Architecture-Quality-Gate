"""Read the active projection using the agent login and Qdrant's reader key."""

import hashlib
import re
from pathlib import Path
from typing import Any

from archguard.ingest.config import MAX_FACTS, MODEL_VERSION
from archguard.ingest.database import Database
from archguard.ingest.indexes import _request
from archguard.projects.package import EXTRACTORS, Project, effective
from archguard.projects.registry import read

from .models import Fact, Projection, Unavailable


def load(
    db: Database, scope: str, project_id: str, *, expected: Project | None = None
) -> Projection:
    if scope not in {"TEAM", "FULL"}:
        raise Unavailable("INVALID_SCOPE")
    row = db.execute(
        """
        SELECT sc.id::text,pr.id::text,pr.revision,p.acl_epoch,s.model_version,sc.collection_name,s.id
        FROM project p JOIN snapshot s ON s.id=p.active_snapshot_id AND s.status='ACTIVE'
        JOIN snapshot_projection sp ON sp.snapshot_id=s.id
        JOIN projection pr ON pr.id=sp.projection_id
        JOIN scope sc ON sc.id=sp.scope_id
        WHERE p.id=%s AND sc.label=%s
    """,
        (project_id, scope),
    ).fetchone()
    if not row or row[4] != MODEL_VERSION:
        raise Unavailable("NO_COMPATIBLE_PROJECTION")
    scope_id, pid, revision, epoch, _, collection, snapshot = row
    if not collection or not re.fullmatch(r"[a-z0-9_]{1,80}", collection):
        raise Unavailable("INVALID_COLLECTION")
    project = read(db, project_id, snapshot=snapshot)
    # The CLI resolves the package before opening its review transaction.
    if expected is not None and effective(project, scope) != effective(expected, scope):
        raise Unavailable("STALE_PROJECTION")
    roles = {key: EXTRACTORS[src["extractor"]] for key, src in project.visible(scope).items()}
    records = db.execute(
        """
        SELECT assertion_id::text,chunk_id::text,document_id::text,doc_key,document_revision,
               page,bbox,extracted_text,subject,predicate,object,qualifier,expected_count,
               coalesce(exhaustive,false),text_hash
        FROM active_evidence
        WHERE project_id=%s AND scope=%s AND scope_id=%s AND projection_id=%s
        ORDER BY assertion_id LIMIT %s
    """,
        (project_id, scope, scope_id, pid, MAX_FACTS + 1),
    ).fetchall()
    if len(records) > MAX_FACTS:
        raise Unavailable("PROJECTION_LIMIT")
    facts = []
    for record in records:
        if hashlib.sha256(record[7].encode()).hexdigest() != record[-1]:
            raise Unavailable("INVALID_TEXT")
        fields = list(record[:-1])
        if fields[3] not in roles:
            raise Unavailable("INVALID_PROJECTION")
        fields[3] = roles[fields[3]]
        fields[6] = tuple(fields[6])
        facts.append(Fact(*fields))
    return Projection(
        scope,
        scope_id,
        pid,
        revision,
        epoch,
        tuple(facts),
        project_id,
        collection,
        frozenset(roles.values()),
    )


def nearest(view: Projection, vector: list[float]) -> dict[str, str]:
    if not view.facts:
        return {}
    if len(vector) != 384:
        raise Unavailable("INVALID_QUERY_VECTOR")
    secret = Path("/run/secrets/qdrant_reader").read_text().strip()
    if not re.fullmatch("[a-f0-9]{64}", secret):
        raise Unavailable("INVALID_VECTOR_CREDENTIALS")
    collection = view.collection
    visible = {f.chunk_id: f for f in view.facts}
    filters = {
        "project_id": view.project_id,
        "scope_id": view.scope_id,
        "projection_id": view.id,
        "model_version": MODEL_VERSION,
    }
    must: list[dict[str, Any]] = [{"key": k, "match": {"value": v}} for k, v in filters.items()]
    must.append({"has_id": list(visible)})
    response = _request(
        "qdrant",
        6333,
        {"api-key": secret},
        f"/collections/{collection}/points/query",
        {
            "query": vector,
            "filter": {"must": must},
            "limit": 12,
            "with_payload": True,
            "with_vector": False,
        },
    )
    hits = response["result"]["points"]
    if response["status"] != "ok" or len(hits) > 12:
        raise Unavailable("INVALID_SEARCH_RESULT")
    passages = {}
    for hit in hits:
        key = hit["id"]
        fact = visible.get(key)
        if fact is None or key in passages:
            raise Unavailable("UNSCOPED_SEARCH_RESULT")
        proof = {
            **filters,
            "chunk_id": key,
            "assertion_id": fact.id,
            "document_id": fact.document_id,
            "text_hash": hashlib.sha256(fact.text.encode()).hexdigest(),
        }
        if any(hit["payload"].get(k) != v for k, v in proof.items()):
            raise Unavailable("UNVERIFIED_SEARCH_RESULT")
        # Never pass free-form payloads from the vector store to the cross-encoder.
        passages[key] = fact.text
    return passages
