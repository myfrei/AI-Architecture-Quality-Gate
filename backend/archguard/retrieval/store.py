"""Read the active projection using the agent login and Qdrant's reader key."""

import hashlib
import re
from pathlib import Path
from typing import Any

from archguard.ingest.config import MAX_FACTS, MODEL_VERSION
from archguard.ingest.database import Database
from archguard.ingest.indexes import _COLLECTIONS, _request

from .models import Fact, Projection, Unavailable


def load(db: Database, scope: str) -> Projection:
    if scope not in _COLLECTIONS:
        raise Unavailable("INVALID_SCOPE")
    row = db.execute(
        """
        SELECT sc.id::text,pr.id::text,pr.revision,p.acl_epoch,s.model_version
        FROM project p JOIN snapshot s ON s.id=p.active_snapshot_id AND s.status='ACTIVE'
        JOIN snapshot_projection sp ON sp.snapshot_id=s.id
        JOIN projection pr ON pr.id=sp.projection_id
        JOIN scope sc ON sc.id=sp.scope_id
        WHERE p.id='quiz' AND sc.label=%s
    """,
        (scope,),
    ).fetchone()
    if not row or row[4] != MODEL_VERSION:
        raise Unavailable("NO_COMPATIBLE_PROJECTION")
    scope_id, pid, revision, epoch, _ = row
    records = db.execute(
        """
        SELECT assertion_id::text,chunk_id::text,document_id::text,doc_key,document_revision,
               page,bbox,extracted_text,subject,predicate,object,qualifier,expected_count,
               coalesce(exhaustive,false),text_hash
        FROM active_evidence
        WHERE project_id='quiz' AND scope=%s AND scope_id=%s AND projection_id=%s
        ORDER BY assertion_id LIMIT %s
    """,
        (scope, scope_id, pid, MAX_FACTS + 1),
    ).fetchall()
    if len(records) > MAX_FACTS:
        raise Unavailable("PROJECTION_LIMIT")
    facts = []
    for record in records:
        if hashlib.sha256(record[7].encode()).hexdigest() != record[-1]:
            raise Unavailable("INVALID_TEXT")
        fields = list(record[:-1])
        fields[6] = tuple(fields[6])
        facts.append(Fact(*fields))
    return Projection(scope, scope_id, pid, revision, epoch, tuple(facts))


def nearest(view: Projection, vector: list[float]) -> dict[str, str]:
    if not view.facts:
        return {}
    if len(vector) != 384:
        raise Unavailable("INVALID_QUERY_VECTOR")
    secret = Path("/run/secrets/qdrant_reader").read_text().strip()
    if not re.fullmatch("[a-f0-9]{64}", secret):
        raise Unavailable("INVALID_VECTOR_CREDENTIALS")
    collection = _COLLECTIONS[view.scope]
    visible = {f.chunk_id: f for f in view.facts}
    filters = {
        "project_id": "quiz",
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
