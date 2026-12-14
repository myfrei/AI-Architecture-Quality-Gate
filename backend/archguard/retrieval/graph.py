"""Read a bounded subgraph, with proof on every edge and scope on every hop."""

import base64
import hashlib
import re
from dataclasses import replace
from pathlib import Path
from typing import Any

from archguard.ingest.config import MAX_FACTS
from archguard.ingest.indexes import _ENDPOINTS, _cypher

from .models import Projection, Routes, Unavailable

# These queries have no user-supplied labels, relationship types or query fragments.
_EDGES = """
MATCH (a)-[r:APPLIES_TO|OWNS|CONSUMED_BY|WRITES]->(b),
      (a)-[proof:SUPPORTED_BY]->(c:Chunk)
WHERE r.assertion_id IN $ids AND r.assertion_id = proof.assertion_id
  AND r.assertion_id = c.assertion_id AND r.chunk_id = proof.chunk_id
  AND c.key = r.chunk_id AND c.chunk_id = r.chunk_id
  AND all(x IN [a,b,c,r,proof] WHERE x.project_id=$project_id
      AND x.scope_id=$scope_id AND x.snapshot_id=$projection_id)
RETURN r.assertion_id,r.chunk_id,labels(a),a.key,type(r),labels(b),b.key,
       r.qualifier,c.document_id,c.text_hash
ORDER BY r.assertion_id LIMIT $limit
"""
_PATHS = """
MATCH (t:Resource)-[c:CONSUMED_BY]->(w:Service)-[r:WRITES]->(d:Resource)
WHERE t.key IN $topics AND c.assertion_id IN $ids AND r.assertion_id IN $ids
  AND all(x IN [t,w,d,c,r] WHERE x.project_id=$project_id
      AND x.scope_id=$scope_id AND x.snapshot_id=$projection_id)
RETURN c.assertion_id,r.assertion_id
ORDER BY t.key,w.key,d.key,c.assertion_id,r.assertion_id LIMIT $limit
"""


def _read(query: str, view: Projection, topics: list[str]) -> list[list[Any]]:
    secret = Path("/run/secrets/neo4j_auth").read_bytes().removesuffix(b"\n")
    if not re.fullmatch(rb"neo4j/[a-f0-9]{64}", secret):
        raise Unavailable("INVALID_GRAPH_CREDENTIALS")
    auth = base64.b64encode(secret.replace(b"/", b":", 1)).decode("ascii")
    params = {
        "project_id": view.project_id,
        "scope_id": view.scope_id,
        "projection_id": view.id,
        "ids": [f.id for f in view.facts],
        "topics": topics,
        "limit": MAX_FACTS + 1,
    }
    result = _cypher(auth, [{"statement": query, "parameters": params}])
    return [entry["row"] for entry in result[0]["data"]]


def verified(view: Projection) -> Projection:
    rows = _read(_EDGES, view, [])
    if len(rows) > MAX_FACTS:
        raise Unavailable("GRAPH_LIMIT")
    expected = {f.id: f for f in view.facts}
    confirmed = []
    for row in rows:
        fact = expected.pop(row[0], None)
        if fact is None:
            raise Unavailable("GRAPH_REFERENCE_MISMATCH")
        start, end = _ENDPOINTS[fact.predicate]
        if row == [
            fact.id,
            fact.chunk_id,
            [start],
            fact.subject,
            fact.predicate,
            [end],
            fact.object,
            fact.qualifier or "",
            fact.document_id,
            hashlib.sha256(fact.text.encode()).hexdigest(),
        ]:
            confirmed.append(fact)
    return replace(view, facts=tuple(confirmed))


def routes(view: Projection, topics: list[str]) -> Routes:
    if not topics or not {"connector-table", "delivery-flow"} <= view.visible_roles:
        return Routes()
    rows = _read(_PATHS, view, topics)
    if len(rows) > MAX_FACTS:
        return Routes()
    # A missing relationship or a partial graph response cannot prove absence.
    expected = {
        (c.id, w.id)
        for c in view.document("connector-table")
        if c.subject in topics
        for w in view.document("delivery-flow")
        if w.subject == c.object
    }
    pairs = tuple((a, b) for a, b in rows)
    if len(pairs) != len(expected) or set(pairs) != expected:
        return Routes()
    return Routes(pairs, view.complete_routes())
