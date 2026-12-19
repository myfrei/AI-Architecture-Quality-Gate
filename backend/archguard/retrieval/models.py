"""Only verified facts from one projection can enter the decision engine."""

from dataclasses import dataclass
from typing import Any

from archguard.ingest.config import ROUTE_SOURCES, SOURCES


class Unavailable(RuntimeError):
    """Stable error code, safe for the local operator."""


@dataclass(frozen=True, slots=True)
class Fact:
    id: str
    chunk_id: str
    document_id: str
    document: str
    revision: int
    page: int
    bbox: tuple[float, ...]
    text: str
    subject: str
    predicate: str
    object: str
    qualifier: str | None
    expected: int
    exhaustive: bool

    def reference(self) -> dict[str, Any]:
        return {
            "id": self.chunk_id,
            "assertion_id": self.id,
            "document": self.document,
            "revision": self.revision,
            "page": self.page,
            "bbox": list(self.bbox),
        }


@dataclass(frozen=True, slots=True)
class Projection:
    scope: str
    scope_id: str
    id: str
    revision: str
    epoch: int
    facts: tuple[Fact, ...]
    project_id: str
    collection: str
    visible_roles: frozenset[str]

    def __post_init__(self) -> None:
        if self.scope not in ("TEAM", "FULL") or any(
            f.document not in SOURCES
            or SOURCES[f.document][1] != f.predicate
            or f.document not in self.visible_roles
            or (f.document == "adr-cdc" and f.subject != "CDC-01")
            or (f.document == "sockets" and f.subject != "WS-01")
            for f in self.facts
        ):
            raise Unavailable("INVALID_PROJECTION")
        if len({f.id for f in self.facts}) != len(self.facts) or len(
            {f.chunk_id for f in self.facts}
        ) != len(self.facts):
            raise Unavailable("AMBIGUOUS_EVIDENCE")

    def document(self, key: str) -> tuple[Fact, ...]:
        return tuple(f for f in self.facts if f.document == key)

    def complete_routes(self) -> bool:
        for key in ROUTE_SOURCES:
            rows = self.document(key)
            if not rows or any(not row.exhaustive or row.expected != len(rows) for row in rows):
                return False
        return True


@dataclass(frozen=True, slots=True)
class Routes:
    # Each tuple is a pair of assertion IDs reached by the typed Neo4j query.
    paths: tuple[tuple[str, str], ...] = ()
    complete: bool = False
