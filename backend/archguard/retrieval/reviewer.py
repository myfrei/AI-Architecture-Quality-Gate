"""Local read-only review of one authenticated projection at a time."""

from functools import cached_property, lru_cache
from typing import Any

from archguard.ingest.database import connect
from archguard.ingest.embeddings import Encoder
from archguard.policy.cdc import evaluate_cdc
from archguard.policy.engine import verify_request
from archguard.projects.package import Project
from archguard.projects.registry import read

from . import graph, store
from .impact import analyze, resolve_documents
from .models import Unavailable
from .rerank import Reranker


@lru_cache(maxsize=1)
def _encoder() -> Encoder:
    return Encoder()


@lru_cache(maxsize=1)
def _reranker() -> Reranker:
    return Reranker()


class Reviewer:
    """Bind the immutable package for one job. Only model sessions are shared."""

    def __init__(self, project: Project) -> None:
        self.manifest = project
        self.rule_hash = project.rules_sha

    @classmethod
    def active(cls, project_id: str) -> "Reviewer":
        with connect("agent") as db:
            return cls(read(db, project_id))

    @cached_property
    def encoder(self) -> Encoder:
        return _encoder()

    @cached_property
    def reranker(self) -> Reranker:
        return _reranker()

    def review(self, request: object, *, scope: str) -> dict[str, Any]:
        fields, changes = verify_request(self.manifest, request)
        topics: set[str] = set()
        for change in changes:
            binding = self.manifest.binding(change.path)
            policy = self.manifest.capture
            if scope == "FULL" and binding and binding[0] == "CDC-01" and policy:
                delta, _ = evaluate_cdc(change, policy, connector=binding[1])
                if delta:
                    topics.update((delta.topic_before, delta.topic_after))
        query = "\n".join(
            [*(change.path for change in changes), fields["diff"][:3000], fields["task"]]
        )[:8192]
        with connect("agent") as db:
            original = store.load(db, scope, self.manifest.project_id, expected=self.manifest)
            view = graph.verified(original)
            paths = graph.routes(view, sorted(topics))
            if not any(
                (binding := self.manifest.binding(c.path))
                and {"DB-01": "ownership", "WS-01": "sockets", "CDC-01": "adr-cdc"}[binding[0]]
                in view.visible_roles
                for c in changes
            ):
                ranked = []
            else:
                candidates = store.nearest(view, self.encoder.query(query))
                ranked = self.reranker.rank(query, candidates)
            report = analyze(self.manifest, fields, changes, view, paths, ranked)
            # Each SELECT sees committed state. Reject a concurrent revocation or publication.
            if store.load(db, scope, self.manifest.project_id) != original:
                raise Unavailable("STALE_PROJECTION")
            return resolve_documents(report, self.manifest)
