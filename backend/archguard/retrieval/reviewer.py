"""Local read-only review of one authenticated projection at a time."""

import re
from functools import cached_property
from pathlib import Path
from typing import Any

from archguard.ingest.database import connect
from archguard.ingest.embeddings import Encoder
from archguard.ingest.models import digest
from archguard.json_input import STRICT_JSON
from archguard.policy.cdc import CONNECTOR_PATH, evaluate_cdc
from archguard.policy.engine import verify_request
from archguard.policy.manifest import MAX_MANIFEST_BYTES, TrustedManifest

from . import graph, store
from .impact import analyze
from .models import Unavailable
from .rerank import Reranker


def _config(path: Path) -> Any:
    with path.open("rb") as stream:
        raw = stream.read(MAX_MANIFEST_BYTES + 1)
    if len(raw) > MAX_MANIFEST_BYTES:
        raise Unavailable("INVALID_CONFIGURATION")
    return STRICT_JSON.decode(raw.decode())


class Reviewer:
    """Cache only local model sessions. Evidence and request state never cross reviews."""

    def __init__(self, root: Path = Path("/app")) -> None:
        config = _config(root / "quiz.json")
        self.manifest = TrustedManifest.from_dict(config)
        self.rule_hash = digest(config["policy"])
        actors = _config(root / "services.json")
        if (
            self.manifest.project_id != "quiz"
            or not isinstance(actors, dict)
            or not all(
                isinstance(s, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", s)
                for pair in actors.items()
                for s in pair
            )
        ):
            raise Unavailable("INVALID_CONFIGURATION")
        self.actors: dict[str, str] = actors

    @cached_property
    def encoder(self) -> Encoder:
        return Encoder()

    @cached_property
    def reranker(self) -> Reranker:
        return Reranker()

    def review(self, request: object, *, scope: str) -> dict[str, Any]:
        fields, changes = verify_request(self.manifest, request)
        topics: set[str] = set()
        for change in changes:
            if scope == "FULL" and CONNECTOR_PATH.fullmatch(change.path):
                delta, _ = evaluate_cdc(change, self.manifest.policy)
                if delta:
                    topics.update((delta.topic_before, delta.topic_after))
        query = "\n".join(
            [*(change.path for change in changes), fields["diff"][:3000], fields["task"]]
        )[:8192]
        with connect("agent") as db:
            original = store.load(db, scope, self.manifest.project_id)
            view = graph.verified(original)
            paths = graph.routes(view, sorted(topics))
            if scope == "TEAM" and all(c.path.endswith("/routes.json") for c in changes):
                ranked = []
            else:
                candidates = store.nearest(view, self.encoder.query(query))
                ranked = self.reranker.rank(query, candidates)
            report = analyze(self.manifest, fields, changes, self.actors, view, paths, ranked)
            # Each SELECT sees committed state. Reject a concurrent revocation or publication.
            if store.load(db, scope, self.manifest.project_id) != original:
                raise Unavailable("STALE_PROJECTION")
            return report
