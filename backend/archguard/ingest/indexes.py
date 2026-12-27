"""Write immutable projection data. Only the PostgreSQL publisher may activate it."""

import base64
import hashlib
import json
import math
import re
from collections import defaultdict
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from typing import Any
from uuid import UUID

from .config import MAX_FACTS, MODEL_VERSION
from .models import Record

_ENDPOINTS = {
    "APPLIES_TO": ("Rule", "Service"),
    "CONSUMED_BY": ("Resource", "Service"),
    "WRITES": ("Service", "Resource"),
    "OWNS": ("Service", "Resource"),
}

_MAX_RESPONSE = 4 * 1024 * 1024
_DIMENSION = 384


def _request(
    host: str,
    port: int,
    auth: dict[str, str],
    path: str,
    body: dict[str, Any],
    method: str = "POST",
) -> dict[str, Any]:
    connection = HTTPConnection(host, port, timeout=30)
    try:
        connection.request(
            method,
            path,
            json.dumps(body, allow_nan=False).encode(),
            {"Content-Type": "application/json", "Accept": "application/json", **auth},
        )
        response = connection.getresponse()
        if response.status != 200:
            raise RuntimeError(f"{host}: unexpected HTTP status {response.status}")
        raw = response.read(_MAX_RESPONSE + 1)
        if len(raw) > _MAX_RESPONSE:
            raise RuntimeError(f"{host}: response too large")
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise RuntimeError(f"{host}: invalid response")
        return data
    finally:
        connection.close()


def _validate(
    allowed: dict[str, str], scope: str, scope_id: str, projection_id: str, records: list[Record]
) -> None:
    if (
        scope not in {"TEAM", "FULL"}
        or len(records) > MAX_FACTS
        or len({r.chunk_id for r in records}) != len(records)
        or len({r.assertion_id for r in records}) != len(records)
        or str(UUID(scope_id)) != scope_id
        or str(UUID(projection_id)) != projection_id
    ):
        raise RuntimeError("Invalid projection identity or record count")
    for record in records:
        fact = record.candidate
        if (
            fact.predicate not in _ENDPOINTS
            or allowed.get(record.document_id) != fact.predicate
            or any(
                str(UUID(i)) != i
                for i in (record.assertion_id, record.chunk_id, record.document_id)
            )
            or (fact.qualifier is not None and len(fact.qualifier) > 128)
            or len(record.vector) != _DIMENSION
            or not math.isclose(math.hypot(*record.vector), 1.0, abs_tol=1e-5)
        ):
            raise RuntimeError("Invalid projection record")


def _payload(record: Record) -> dict[str, Any]:
    fact = record.candidate
    return {
        "chunk_id": record.chunk_id,
        "document_id": record.document_id,
        "assertion_id": record.assertion_id,
        "page": fact.page,
        "bbox": [float(x) for x in fact.bbox],
        "cells": [float(x) for cell in fact.cells for x in cell],
        "text_hash": hashlib.sha256(fact.text.encode()).hexdigest(),
        "model_version": MODEL_VERSION,
        "subject": fact.subject,
        "predicate": fact.predicate,
        "object": fact.object,
        "qualifier": fact.qualifier or "",
    }


def _same_payload(actual: dict[str, Any], expected: dict[str, Any]) -> bool:
    # Qdrant's JSON round trip may change a binary64 coordinate by one unit.
    if actual.keys() != expected.keys():
        return False
    for key, value in expected.items():
        if key in {"bbox", "cells"}:
            coords = actual[key]
            if (
                not isinstance(coords, list)
                or len(coords) != len(value)
                or any(
                    type(a) not in (float, int)
                    or abs(a - b) > 2 * math.ulp(b)
                    or not math.isfinite(a)
                    for a, b in zip(coords, value, strict=True)
                )
            ):
                return False
        elif actual[key] != value or type(actual[key]) is not type(value):
            return False
    return True


def _vectors(
    collection: str, context: dict[str, str], records: list[Record], secret: str, verify_only: bool
) -> None:
    api = f"/collections/{collection}/points"
    headers = {"api-key": secret}
    points: dict[str, dict[str, Any]] = {
        r.chunk_id: {"id": r.chunk_id, "payload": context | _payload(r), "vector": r.vector}
        for r in records
    }
    if points and not verify_only:
        result = _request(
            "qdrant",
            6333,
            headers,
            api + "?wait=true",
            {"update_mode": "insert_only", "points": list(points.values())},
            "PUT",
        )
        if result["status"] != "ok" or result["result"]["status"] != "completed":
            raise RuntimeError("Qdrant: write not completed")

    filters = [{"key": k, "match": {"value": v}} for k, v in context.items()]
    response = _request(
        "qdrant",
        6333,
        headers,
        api + "/scroll",
        {
            "filter": {"must": filters},
            "limit": len(points) + 1,
            "with_payload": True,
            "with_vector": True,
        },
    )
    result = response["result"]
    if (
        response["status"] != "ok"
        or result["next_page_offset"] is not None
        or len(result["points"]) != len(points)
    ):
        raise RuntimeError("Qdrant: projection size mismatch")
    for point in result["points"]:
        expected = points.pop(point["id"], None)
        if (
            expected is None
            or not _same_payload(point["payload"], expected["payload"])
            or len(point["vector"]) != _DIMENSION
            # Cosine vectors are stored with float32 rounding.
            or not all(
                math.isclose(x, y, abs_tol=1e-6)
                for x, y in zip(point["vector"], expected["vector"], strict=True)
            )
        ):
            raise RuntimeError("Qdrant: projection mismatch")


def graph_auth() -> str:
    key = Path("/run/secrets/neo4j_auth").read_bytes().removesuffix(b"\n")
    if not re.fullmatch(rb"neo4j/[a-f0-9]{64}", key):
        raise RuntimeError("Invalid index credentials")
    return base64.b64encode(key.replace(b"/", b":", 1)).decode("ascii")


def _cypher(auth: str, statements: list[dict[str, Any]]) -> list[dict[str, Any]]:
    response = _request(
        "neo4j",
        7474,
        {"Authorization": f"Basic {auth}"},
        "/db/neo4j/tx/commit",
        {"statements": statements},
    )
    results = response["results"]
    if response["errors"] != [] or not isinstance(results, list) or len(results) != len(statements):
        raise RuntimeError("Neo4j: transaction failed")
    return results


_KEYS = "project_id: $project_id, scope_id: $scope_id, snapshot_id: $snapshot_id"
_NODE_READ = f"MATCH (n {{{_KEYS}}}) RETURN labels(n), properties(n) LIMIT {3 * MAX_FACTS + 1}"
_EDGE_READ = f"""
MATCH (s)-[r {{{_KEYS}}}]->(t)
RETURN labels(s), s.key, type(r), properties(r), labels(t), t.key,
       all(n IN [s,t] WHERE n.project_id=$project_id AND n.scope_id=$scope_id
                         AND n.snapshot_id=$snapshot_id)
LIMIT {2 * MAX_FACTS + 1}
"""
_BOUNDARY_READ = f"""
MATCH (s {{{_KEYS}}})-[r]-()
WHERE NOT coalesce(r.project_id=$project_id AND r.scope_id=$scope_id AND r.snapshot_id=$snapshot_id, false)
RETURN count(r)
"""


def _graph(context: dict[str, str], records: list[Record], auth: str, verify_only: bool) -> None:
    nodes: dict[tuple[str, str], dict[str, Any]] = {}
    links: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        fact = record.candidate
        left, right = _ENDPOINTS[fact.predicate]
        for label, key in ((left, fact.subject), (right, fact.object)):
            nodes[label, key] = {**context, "key": key}
        nodes["Chunk", record.chunk_id] = {**context, "key": record.chunk_id, **_payload(record)}
        reference = {**context, "assertion_id": record.assertion_id, "chunk_id": record.chunk_id}
        links[left, fact.predicate, right].append(
            {
                "src": fact.subject,
                "dst": fact.object,
                "props": {**reference, "qualifier": fact.qualifier or ""},
            }
        )
        links[left, "SUPPORTED_BY", "Chunk"].append(
            {"src": fact.subject, "dst": record.chunk_id, "props": reference}
        )

    writes = []
    # All interpolated labels and relationship types come from the closed vocabulary above.
    for label in sorted({label for label, _ in nodes}):
        rows = [n for (kind, _), n in nodes.items() if kind == label]
        statement = f"UNWIND $rows AS row MERGE (n:{label} {{{_KEYS}, key: row.key}}) ON CREATE SET n += row"
        writes.append({"statement": statement, "parameters": {**context, "rows": rows}})
    expected_links = {}
    for (left, rel, right), edges in links.items():
        identity = _KEYS + ", assertion_id: row.props.assertion_id"
        if rel == "SUPPORTED_BY":
            identity += ", chunk_id: row.props.chunk_id"
        statement = f"""
            UNWIND $rows AS row
            MATCH (s:{left} {{{_KEYS}, key: row.src}})
            MATCH (t:{right} {{{_KEYS}, key: row.dst}})
            MERGE (s)-[r:{rel} {{{identity}}}]->(t)
            ON CREATE SET r += row.props
        """
        writes.append({"statement": statement, "parameters": {**context, "rows": edges}})
        for edge in edges:
            expected_links[rel, edge["props"]["assertion_id"]] = [
                [left],
                edge["src"],
                rel,
                edge["props"],
                [right],
                edge["dst"],
                True,
            ]
    if writes and not verify_only:
        _cypher(auth, writes)

    seen_nodes, seen_edges, boundary = _cypher(
        auth,
        [
            {"statement": stmt, "parameters": context}
            for stmt in (_NODE_READ, _EDGE_READ, _BOUNDARY_READ)
        ],
    )
    if boundary["data"][0]["row"] != [0]:
        raise RuntimeError("Neo4j: cross-projection relationship")
    for item in seen_nodes["data"]:
        labels, props = item["row"]
        if len(labels) != 1 or nodes.pop((labels[0], props["key"]), None) != props:
            raise RuntimeError("Neo4j: node mismatch")
    for item in seen_edges["data"]:
        row = item["row"]
        if expected_links.pop((row[2], row[3]["assertion_id"]), None) != row:
            raise RuntimeError("Neo4j: relationship mismatch")
    if nodes or expected_links:
        raise RuntimeError("Neo4j: incomplete projection")


def _admin_key() -> str:
    vector_key = Path("/run/secrets/qdrant_admin").read_bytes().removesuffix(b"\n")
    if not re.fullmatch(rb"[a-f0-9]{64}", vector_key):
        raise RuntimeError("Invalid index credentials")
    return vector_key.decode("ascii")


def purge_indexes(project_id: str, collection: str, scope_id: UUID, projection_id: UUID) -> None:
    """Called under the publisher lock. Never detach a foreign edge or drop a collection."""
    if not re.fullmatch(r"[a-z0-9_]{1,80}", collection):
        raise RuntimeError("Invalid collection")
    context = {"project_id": project_id, "scope_id": str(scope_id)}
    graph = {**context, "snapshot_id": str(projection_id)}
    vectors = {**context, "projection_id": str(projection_id)}
    auth, key = graph_auth(), _admin_key()
    # Both statements are a single transaction. A remaining incident edge aborts DELETE.
    _cypher(
        auth,
        [
            {
                "statement": f"MATCH (a {{{_KEYS}}})-[r {{{_KEYS}}}]->(b {{{_KEYS}}}) DELETE r",
                "parameters": graph,
            },
            {"statement": f"MATCH (n {{{_KEYS}}}) DELETE n", "parameters": graph},
        ],
    )
    _graph(graph, [], auth, True)
    filters = [{"key": k, "match": {"value": v}} for k, v in vectors.items()]
    result = _request(
        "qdrant",
        6333,
        {"api-key": key},
        f"/collections/{collection}/points/delete?wait=true",
        {"filter": {"must": filters}},
    )
    if result["status"] != "ok" or result["result"]["status"] != "completed":
        raise RuntimeError("Qdrant: delete not completed")
    _vectors(collection, vectors, [], key, True)


def publish_indexes(
    project_id: str,
    collection: str,
    scope: str,
    scope_id: str,
    projection_id: str,
    records: list[Record],
    *,
    allowed: dict[str, str],
    verify_only: bool = False,
) -> None:
    """Insert and read back a single approved projection without overwriting existing data."""
    try:
        if not re.fullmatch(r"[a-z0-9_]{1,80}", collection):
            raise RuntimeError("Invalid collection")
        _validate(allowed, scope, scope_id, projection_id, records)
        vector_key = _admin_key()
        auth = graph_auth()
        context = {"project_id": project_id, "scope_id": scope_id}
        _graph({**context, "snapshot_id": projection_id}, records, auth, verify_only)
        _vectors(
            collection,
            {**context, "projection_id": projection_id},
            records,
            vector_key,
            verify_only,
        )
    except (
        HTTPException,
        OSError,
        ValueError,
        TypeError,
        RecursionError,
        KeyError,
        IndexError,
        AttributeError,
        OverflowError,
    ):
        raise RuntimeError("Index publication or verification failed") from None
