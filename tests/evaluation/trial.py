"""Isolated inference. No case IDs, rubric, catalog, gate decision or free-form output."""

from __future__ import annotations

import json
import sys
from typing import Any

from archguard.agent.explanation import Prompt
from archguard.agent.generation import generate
from archguard.ingest.database import connect
from archguard.json_input import STRICT_JSON
from archguard.policy.cdc import CONNECTOR_PATH, read_capture
from archguard.policy.engine import verify_request
from archguard.policy.models import FileChange
from archguard.retrieval import graph, store
from archguard.retrieval.models import Fact, Projection
from archguard.retrieval.reviewer import Reviewer

from .protocol import MODES, SCHEMA, SYSTEM, fingerprint, valid


class TrialError(Exception):
    """Fixed status, without source or model content."""


def _projection() -> Projection:
    with connect("agent") as db:
        return store.load(db, "FULL", "quiz")


def _key(f: Fact) -> str:
    return fingerprint((f.document, f.page, f.subject, f.predicate, f.object, f.qualifier))


def overlay(change: FileChange) -> dict[str, list[str | int]]:
    connector = CONNECTOR_PATH.fullmatch(change.path)
    if connector is None:
        return {}
    capture = read_capture(change.after)
    if capture.issue is not None:
        raise TrialError("Unsupported patch")
    patches: dict[str, list[str | int]] = {
        f"d{n}": [table, "CAPTURED_BY", connector[1], capture.tables[table]]
        for n, table in enumerate(sorted(capture.tables), 1)
    }
    patches[f"d{len(patches) + 1}"] = [connector[1], "PUBLISHES", capture.topic, capture.topic_line]
    return patches


def expand(view: Projection, change: FileChange) -> tuple[list[Fact], bool]:
    """Only add graph-confirmed anchors and directed paths, without evaluating the policy."""
    checked = graph.verified(view)
    if checked != view:
        raise TrialError("Incomplete graph")
    connector = CONNECTOR_PATH.fullmatch(change.path)
    if connector:
        routes = graph.routes(checked, [read_capture(change.after).topic])
        ids = {key for pair in routes.paths for key in pair}
        return [
            f
            for f in checked.facts
            if f.id in ids or (f.document == "adr-cdc" and f.object == connector[1])
        ], routes.complete
    if change.path.endswith("/update.sql"):
        table = change.after.split()[1].lower()
        return [f for f in checked.document("ownership") if f.object == table], False
    if change.path.endswith("/routes.json"):
        return list(checked.document("sockets")), False
    raise TrialError("Unsupported patch")


def _infer(payload: dict[str, Any]) -> dict[str, Any] | None:
    user = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    raw = generate(Prompt(SYSTEM, user, SCHEMA), 30.0)
    if raw is None:
        raise TrialError("Serving failure")
    try:
        answer = STRICT_JSON.decode(raw)
    except (ValueError, RecursionError):
        return None
    return dict(answer) if valid(answer) else None


def experiment(requests: list[dict[str, str]], expected: dict[str, str]) -> None:
    reviewer = Reviewer.active("quiz")
    view = _projection()
    facts = sorted(view.facts, key=_key)
    # Pin the demonstration registry before any model input. Alias one assertion and chunk
    # together, never expose their persistent IDs to the language model or the host.
    keys = [_key(f) for f in facts]
    if len(keys) != len(expected) or set(keys) != set(expected) or not view.complete_routes():
        raise TrialError("Wrong demonstration snapshot")
    refs = {f.chunk_id: expected[_key(f)] for f in facts}
    registry = {refs[f.chunk_id]: [f.subject, f.predicate, f.object, f.qualifier] for f in facts}
    route_ids = {refs[f.chunk_id] for f in facts if f.predicate in ("CONSUMED_BY", "WRITES")}
    for n, data in enumerate(requests):
        print(f"Trial batch {n + 1}/{len(requests)}", file=sys.stderr)
        fields, changes = verify_request(reviewer.manifest, data)
        (change,) = changes
        patch = overlay(change)
        # Reuse the same FULL Qdrant shortlist and cross-encoder order in both RAG arms.
        query = "\n".join([change.path, fields["diff"][:3000], fields["task"]])[:8192]
        candidates = store.nearest(view, reviewer.encoder.query(query))
        ranked = [refs[key] for key in reviewer.reranker.rank(query, candidates)]
        extra, complete = expand(view, change)
        graph_ids = list(dict.fromkeys([*ranked, *sorted(refs[f.chunk_id] for f in extra)]))
        for mode, ids in zip(MODES, ([], ranked, graph_ids), strict=True):
            if view != _projection():
                raise TrialError("Snapshot changed")
            closed = bool(patch and (route_ids <= set(ids) or (mode == "graph" and complete)))
            answer = _infer(
                {
                    "task": fields["task"],
                    "diff": fields["diff"],
                    "patch_edges_with_line": patch,
                    "facts": {k: registry[k] for k in ids},
                    "complete_routes_for_topic": closed,
                }
            )
            if view != _projection():
                raise TrialError("Snapshot changed")
            if n == 0:  # Unscored smoke input.
                if answer is None:
                    raise TrialError("Invalid pilot response")
                break
            print(json.dumps({"mode": mode, "sources": ids, "complete": closed, "answer": answer}))


if __name__ == "__main__":
    try:
        batch = json.load(sys.stdin)
        experiment(batch["requests"], batch["snapshot"])
    except TrialError as error:
        sys.exit(str(error))
    except Exception:
        # Keep SQL, inference output and document content out of container logs.
        sys.exit("EVALUATION_FAILED")
