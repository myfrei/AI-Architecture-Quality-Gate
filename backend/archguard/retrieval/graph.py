"""Cross-check the bounded subgraph returned by the private read facade."""

import hashlib
import json
import socket
from dataclasses import replace
from typing import Any

from archguard import ipc
from archguard.graph_reader import MAX_REPLY, MAX_REQUEST, SOCKET
from archguard.ingest.config import MAX_FACTS
from archguard.ingest.indexes import _ENDPOINTS

from .models import Projection, Routes, Unavailable


def _read(op: str, view: Projection, topics: list[str]) -> list[list[Any]]:
    request = json.dumps(
        {
            "op": op,
            "project_id": view.project_id,
            "scope_id": view.scope_id,
            "projection_id": view.id,
            "ids": [f.id for f in view.facts],
            "topics": topics,
        }
    ).encode()
    if len(request) > MAX_REQUEST:
        raise Unavailable("GRAPH_LIMIT")
    try:
        with socket.socket(socket.AF_UNIX) as conn:
            conn.settimeout(32)
            conn.connect(str(SOCKET))
            ipc.send(conn, request)
            rows = json.loads(ipc.receive(conn, MAX_REPLY))
    except ValueError:
        raise OSError("GRAPH_UNAVAILABLE") from None
    width = 10 if op == "edges" else 2
    if not isinstance(rows, list) or not all(
        isinstance(row, list) and len(row) == width for row in rows
    ):
        raise Unavailable("GRAPH_REFERENCE_MISMATCH")
    return rows


def verified(view: Projection) -> Projection:
    rows = _read("edges", view, [])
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
    rows = _read("paths", view, topics)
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
