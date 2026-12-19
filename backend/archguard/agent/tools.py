"""Request-local evidence for the review graph. Only trusted code selects tools."""

from dataclasses import dataclass, field, replace
from typing import Any, Literal

from archguard.ingest.database import connect
from archguard.policy.cdc import evaluate_cdc
from archguard.policy.engine import verify_request
from archguard.policy.models import CaptureDelta, FileChange
from archguard.retrieval import graph, store
from archguard.retrieval.impact import analyze
from archguard.retrieval.models import Projection, Routes, Unavailable
from archguard.retrieval.reviewer import Reviewer

Tool = Literal["CDC", "OWNERSHIP", "SOCKETS"]


@dataclass(frozen=True, slots=True)
class Parsed:
    scope: str
    fields: dict[str, str] = field(repr=False)
    changes: tuple[FileChange, ...] = field(repr=False)
    deltas: tuple[CaptureDelta, ...] = field(repr=False)
    projection: Projection = field(repr=False)
    bindings: dict[str, tuple[str, str]] = field(repr=False)

    @property
    def topics(self) -> set[str]:
        return {delta.topic_after for delta in self.deltas} if self.scope == "FULL" else set()


@dataclass(frozen=True, slots=True)
class Search:
    view: Projection = field(repr=False)
    query: str = field(repr=False)
    candidates: dict[str, str] = field(repr=False)
    focus: str | None


@dataclass(frozen=True, slots=True)
class Plan:
    tools: tuple[Tool, ...]
    focus: str | None


@dataclass(frozen=True, slots=True)
class Result:
    view: Projection | None = field(default=None, repr=False)
    routes: Routes = Routes()


def _load(scope: str, project_id: str) -> Projection:
    with connect("agent") as db:
        return store.load(db, scope, project_id)


def _check_revision(parsed: Parsed) -> None:
    if _load(parsed.scope, parsed.fields["project_id"]) != parsed.projection:
        raise Unavailable("STALE_PROJECTION")


def _tools(parsed: Parsed) -> tuple[Tool, ...]:
    needed = {code for code, _ in parsed.bindings.values()}
    catalog: dict[str, Tool] = {"CDC-01": "CDC", "DB-01": "OWNERSHIP", "WS-01": "SOCKETS"}
    return tuple(tool for code, tool in catalog.items() if code in needed)


def _consumers(view: Projection, topics: set[str]) -> set[str]:
    return {f.object for f in view.document("connector-table") if f.subject in topics}


def _selection(parsed: Parsed, focus: str | None) -> Projection:
    tools = _tools(parsed)
    subscribers = _consumers(parsed.projection, parsed.topics)
    if focus is not None and (
        focus != "WRITES" or not subscribers or not parsed.projection.document("delivery-flow")
    ):
        raise Unavailable("INVALID_FOCUS")
    docs = set()
    if "CDC" in tools:
        docs.add("adr-cdc")
        if parsed.topics:
            docs.add("connector-table")
            # With no downstream consumer, check both complete registries in one pass.
            # Otherwise only a graph-confirmed subscription opens a targeted second pass.
            if focus == "WRITES" or not subscribers:
                docs.add("delivery-flow")
    if "OWNERSHIP" in tools:
        docs.add("ownership")
    if "SOCKETS" in tools:
        docs.add("sockets")
    facts = tuple(f for f in parsed.projection.facts if f.document in docs)
    return replace(parsed.projection, facts=facts)


def _query(parsed: Parsed, focus: str | None) -> str:
    # Search by validated paths and typed resources. Never embed task prose or SQL literals.
    if focus == "WRITES":
        workers = sorted(_consumers(parsed.projection, parsed.topics))
        return ("В какие таблицы записывают обработчики " + " ".join(workers))[:8192]
    terms = [c.path for c in parsed.changes if c.path in parsed.bindings]
    for tool in _tools(parsed):
        if tool == "CDC":
            terms.append("Правило захвата таблиц CDC")
            terms.extend(
                f.subject
                for f in parsed.projection.document("connector-table")
                if f.subject in parsed.topics
            )
        elif tool == "OWNERSHIP":
            terms.append("Владелец таблицы и сервис, которому разрешена запись")
            tables = {row.object for row in parsed.projection.document("ownership")}
            for change in parsed.changes:
                if parsed.bindings.get(change.path, ("", ""))[0] == "DB-01":
                    tokens = change.after.lower().split(maxsplit=2)
                    if len(tokens) == 3 and tokens[0] == "update" and tokens[1] in tables:
                        terms.append(tokens[1])
        else:
            terms.append("Клиентские маршруты WebSocket и шлюз")
    return " ".join(terms)[:8192]


@dataclass(frozen=True, slots=True)
class Tools:
    reviewer: Reviewer

    def parse(self, request: dict[str, str], scope: str) -> Parsed:
        fields, changes = verify_request(self.reviewer.manifest, request)
        identity = {key: fields[key] for key in ("project_id", "base_sha", "head_sha")}
        view = _load(scope, fields["project_id"])
        if view.scope != scope or view.project_id != fields["project_id"]:
            raise Unavailable("INVALID_SCOPE")
        deltas = []
        bindings = {}
        anchor = {"CDC-01": "adr-cdc", "DB-01": "ownership", "WS-01": "sockets"}
        for change in changes:
            binding = self.reviewer.manifest.binding(change.path)
            if not binding or anchor[binding[0]] not in view.visible_roles:
                continue
            bindings[change.path] = binding
            policy = self.reviewer.manifest.capture
            if binding[0] == "CDC-01" and policy:
                delta, _ = evaluate_cdc(change, policy, connector=binding[1])
                if delta:
                    deltas.append(delta)
        return Parsed(scope, identity, changes, tuple(deltas), view, bindings)

    def retrieve(self, parsed: Parsed, focus: str | None) -> Search:
        _check_revision(parsed)
        view = _selection(parsed, focus)
        # SQL anchors stay mandatory regardless of their position among semantic neighbours.
        target = view
        if focus == "WRITES":
            target = replace(view, facts=view.document("delivery-flow"))
        query = _query(parsed, focus)
        candidates = (
            store.nearest(target, self.reviewer.encoder.query(query)) if target.facts else {}
        )
        return Search(view, query, candidates, focus)

    def rerank(self, search: Search) -> list[str]:
        if not search.candidates:
            return []
        return self.reviewer.reranker.rank(search.query, search.candidates)

    def plan(self, parsed: Parsed, search: Search, ranked: list[str], focus: str | None) -> Plan:
        if search.focus != focus or not set(ranked) <= search.candidates.keys():
            raise Unavailable("INVALID_SEARCH_RESULT")
        return Plan(_tools(parsed), focus)

    def call(self, parsed: Parsed, search: Search, plan: Plan) -> Result:
        if (
            plan.tools != _tools(parsed)
            or plan.focus != search.focus
            or search.view != _selection(parsed, plan.focus)
        ):
            raise Unavailable("INVALID_PLAN")
        if not plan.tools:
            return Result()
        # Verify ownership, gateway and CDC anchors in one bounded, scoped Cypher query.
        view = graph.verified(search.view)
        routes = Routes()
        if parsed.topics and view.document("delivery-flow"):
            topics = parsed.topics | {delta.topic_before for delta in parsed.deltas}
            routes = graph.routes(view, sorted(topics))
        return Result(view, routes)

    def verify(self, parsed: Parsed, search: Search, plan: Plan, result: Result) -> str | None:
        if not plan.tools:
            return None
        if result.view is None:
            raise Unavailable("MISSING_TOOL_RESULT")
        if (
            plan.focus is None
            and not search.view.document("delivery-flow")
            and _consumers(result.view, parsed.topics)
            and parsed.projection.document("delivery-flow")
        ):
            return "WRITES"
        return None

    def decide(
        self, parsed: Parsed, search: Search, ranked: list[str], result: Result
    ) -> dict[str, Any]:
        _check_revision(parsed)
        view = result.view or replace(search.view, facts=())
        # A graph read may discard unproven anchors, but must never add facts from another run.
        approved = _selection(parsed, search.focus)
        same_projection = replace(view, facts=approved.facts) == approved
        if not same_projection or not set(view.facts) <= set(approved.facts):
            raise Unavailable("INVALID_PROJECTION")
        return analyze(
            self.reviewer.manifest,
            parsed.fields,
            parsed.changes,
            view,
            result.routes,
            ranked,
        )
