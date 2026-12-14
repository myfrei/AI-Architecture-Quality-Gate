"""Read-only replay of impact proofs within the review worker, without model calls."""

import json
import sys
from typing import Any


def main() -> None:
    from archguard.ingest.database import connect
    from archguard.policy.engine import verify_request
    from archguard.retrieval import graph, store
    from archguard.retrieval.impact import analyze
    from archguard.retrieval.reviewer import Reviewer

    reviewer = Reviewer()
    decisions: list[dict[str, Any]] = []
    with connect("agent") as db:
        original = store.load(db, "FULL", "quiz")
        view = graph.verified(original)
        if view != original:
            raise ValueError("Incomplete graph")
        # A single snapshot suffices. The path evaluator filters by the post-image topic.
        topics = sorted({f.subject for f in view.document("connector-table")})
        paths = graph.routes(view, topics)
        for request in json.load(sys.stdin):
            fields, changes = verify_request(reviewer.manifest, request)
            raw = analyze(reviewer.manifest, fields, changes, reviewer.actors, view, paths, [])
            decisions.append(
                {
                    "verdict": raw["verdict"],
                    "cycle": raw.get("capture_cycle"),
                    "evidence": raw["evidence"],
                    "paths": [f["edges"] for f in raw["findings"] if "edges" in f],
                    "rules": [f["rule"] for f in raw["findings"] if "rule" in f],
                }
            )
        if original != store.load(db, "FULL", "quiz"):
            raise ValueError("Published projection changed")
    facts = [
        {
            **f.reference(),
            "predicate": f.predicate,
            "subject": f.subject,
            "object": f.object,
            "qualifier": f.qualifier,
        }
        for f in view.facts
    ]
    # The host compares transient IDs and discards them. Do not send source text or prompts.
    print(json.dumps({"revision": view.revision, "facts": facts, "decisions": decisions}))


if __name__ == "__main__":
    main()
