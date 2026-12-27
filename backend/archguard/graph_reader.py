"""The only graph operations available to retrieval, served over a private Unix socket."""

import json
import re
import socket
from http.client import HTTPException
from pathlib import Path
from typing import Any
from uuid import UUID

from archguard import ipc
from archguard.ingest.config import MAX_FACTS
from archguard.ingest.indexes import _cypher, graph_auth
from archguard.json_input import STRICT_JSON
from archguard.projects.package import ID

SOCKET = Path("/graph/read.sock")
MAX_REQUEST = 48 * 1024
MAX_REPLY = 1024 * 1024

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
_QUERIES = {"edges": _EDGES, "paths": _PATHS}


def _uuid(value: object) -> bool:
    return isinstance(value, str) and str(UUID(value)) == value


def query(request: object) -> list[list[Any]]:
    if not isinstance(request, dict) or set(request) != {
        "op",
        "project_id",
        "scope_id",
        "projection_id",
        "ids",
        "topics",
    }:
        raise ValueError("Invalid graph request")
    op, ids, topics = request["op"], request["ids"], request["topics"]
    if (
        not isinstance(op, str)
        or op not in _QUERIES
        or not isinstance(request["project_id"], str)
        or not re.fullmatch(ID, request["project_id"])
        or not _uuid(request["scope_id"])
        or not _uuid(request["projection_id"])
        or not isinstance(ids, list)
        or len(ids) > MAX_FACTS
        or not all(_uuid(i) for i in ids)
        or len(ids) != len(set(ids))
        or not isinstance(topics, list)
        or len(topics) > MAX_FACTS
        or bool(topics) != (op == "paths")
        or not all(
            isinstance(t, str) and re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,248}", t)
            for t in topics
        )
    ):
        raise ValueError("Invalid graph parameters")
    params = {k: v for k, v in request.items() if k != "op"}
    params["limit"] = MAX_FACTS + 1
    result = _cypher(graph_auth(), [{"statement": _QUERIES[op], "parameters": params}])
    return [entry["row"] for entry in result[0]["data"]]


def _serve(conn: socket.socket) -> None:
    try:
        request = STRICT_JSON.decode(ipc.receive(conn, MAX_REQUEST).decode("utf-8"))
        data = json.dumps(query(request), allow_nan=False).encode()
    except (HTTPException, KeyError, IndexError, TypeError, RuntimeError, ValueError, OSError):
        data = b""
    ipc.send(conn, data if len(data) <= MAX_REPLY else b"")


if __name__ == "__main__":
    ipc.serve(SOCKET, _serve, slots=2)
