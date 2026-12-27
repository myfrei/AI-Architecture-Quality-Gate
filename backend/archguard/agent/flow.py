"""One typed review per invocation, with at most one targeted return to retrieval."""

import time
from collections.abc import Callable
from dataclasses import dataclass
from http.client import HTTPException
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime

from archguard import telemetry
from archguard.api.reports import report
from archguard.retrieval.impact import resolve_documents
from archguard.retrieval.models import Unavailable

from .contracts import JOB_SECONDS, Job, Outcome, Step
from .explanation import Prompt, prepare, render, with_context
from .tools import Parsed, Plan, Result, Search, Tools

Generator = Callable[[Prompt, float], str | None]


@dataclass(frozen=True, slots=True)
class _Run:
    job: Job
    authorize: Callable[[], None]
    deadline: float

    on_stage: Callable[[str], None] | None

    def check(self, stage: str) -> None:
        self.authorize()
        if time.monotonic() >= self.deadline:
            raise TimeoutError("REVIEW_TIMEOUT")
        if self.on_stage is not None:
            self.on_stage(stage)


class _Memory(TypedDict, total=False):
    rounds: int
    focus: str | None
    parsed: Parsed
    search: Search
    ranked: list[str]
    selected: Plan
    result: Result
    verified: tuple[Search, list[str], Result]
    raw: dict[str, Any]
    template: dict[str, Any]
    prompt: Prompt | None
    draft: str | None
    public: dict[str, Any]
    incomplete: bool


def _incomplete(parsed: Parsed) -> dict[str, Any]:
    # The patch was verified, but a mandatory data source could not be consulted.
    change = parsed.changes[0]
    return {
        **parsed.fields,
        "scope": parsed.scope,
        "revision": parsed.projection.revision,
        "verdict": "REVIEW",
        "findings": [
            {
                "outcome": "UNCERTAIN",
                "file": change.path,
                "line": change.target_line(),
                "reason": "Проверка источников прервана. Повторите её после восстановления сервиса.",
                "sources": [],
            }
        ],
        "evidence": [],
    }


class Agent:
    """Compile once, keep the graph stateless between invocations."""

    def __init__(self, tools: Tools, generate: Generator | None = None) -> None:
        self.tools = tools
        self.generate = generate
        graph = StateGraph(_Memory, context_schema=_Run)
        graph.add_node("authorize", self._authorize)
        graph.add_node("parse", self._parse)
        graph.add_node("retrieve", self._retrieve)
        graph.add_node("rerank", self._rerank)
        graph.add_node("plan", self._plan)
        graph.add_node("call", self._call)
        graph.add_node("verify", self._verify)
        graph.add_node("decide", self._decide)
        graph.add_node("explain", self._explain)
        graph.add_node("guard", self._guard)
        graph.add_edge(START, "authorize")
        graph.add_edge("authorize", "parse")
        graph.add_edge("parse", "retrieve")
        graph.add_conditional_edges(
            "retrieve", lambda s: s.get("incomplete", False), {True: "decide", False: "rerank"}
        )
        graph.add_edge("rerank", "plan")
        graph.add_conditional_edges(
            "plan", lambda s: bool(s["selected"].tools), {True: "call", False: "verify"}
        )
        graph.add_edge("call", "verify")
        graph.add_conditional_edges(
            "verify", lambda s: s["focus"] is not None, {True: "retrieve", False: "decide"}
        )
        graph.add_conditional_edges(
            "decide", lambda s: s["prompt"] is not None, {True: "explain", False: "guard"}
        )
        graph.add_edge("explain", "guard")
        graph.add_edge("guard", END)
        self.graph = graph.compile()

    def review(
        self,
        job: Job,
        authorize: Callable[[], None],
        *,
        on_stage: Callable[[str], None] | None = None,
    ) -> Outcome:
        ctx = _Run(job, authorize, time.monotonic() + JOB_SECONDS, on_stage)
        steps: list[Step] = []
        raw = public = None
        for update in self.graph.stream(
            {"rounds": 0, "focus": None},
            context=ctx,
            config={"recursion_limit": 20},
            stream_mode="updates",
        ):
            for name, changes in update.items():
                tool = None
                if name == "plan":
                    tool = ".".join(changes["selected"].tools) or None
                elif name == "verify":
                    tool = changes["focus"]
                elif name == "decide":
                    raw = changes["raw"]
                elif name == "guard":
                    public = changes["public"]
                    tool = public["explanation_mode"]
                steps.append(Step(name, tool))
        if raw is None or public is None or time.monotonic() >= ctx.deadline:
            raise Unavailable("INCOMPLETE_REVIEW")
        project = self.tools.reviewer.manifest
        return Outcome(
            resolve_documents(raw, project), resolve_documents(public, project), tuple(steps)
        )

    def _authorize(self, state: _Memory, runtime: Runtime[_Run]) -> _Memory:
        with telemetry.step("authorize"):
            runtime.context.check("authorize")
            return {"incomplete": False}

    def _parse(self, state: _Memory, runtime: Runtime[_Run]) -> _Memory:
        with telemetry.step("parse"):
            job = runtime.context.job
            if (
                self.tools.reviewer.rule_hash != job.rule_hash
                or self.tools.reviewer.manifest.version != job.package_version
                or self.tools.reviewer.manifest.project_id != job.project_id
                or job.body["project_id"] != job.project_id
            ):
                raise Unavailable("STALE_PROJECTION")
            parsed = self.tools.parse(job.body, job.scope)
            if parsed.projection.id != str(job.projection_id) or parsed.projection.scope_id != str(
                job.scope_id
            ):
                raise Unavailable("STALE_PROJECTION")
            return {"parsed": parsed}

    def _retrieve(self, state: _Memory, runtime: Runtime[_Run]) -> _Memory:
        with telemetry.step("retrieve") as span:
            runtime.context.check("retrieve")
            rounds = state["rounds"] + 1
            if rounds > 2:
                raise Unavailable("RETRIEVAL_LIMIT")
            try:
                search = self.tools.retrieve(state["parsed"], state["focus"])
            except (OSError, HTTPException):
                span.outcome("fallback")
                return {"incomplete": True, "rounds": rounds}
            return {"search": search, "rounds": rounds, "result": Result()}

    def _rerank(self, state: _Memory) -> _Memory:
        with telemetry.step("rerank"):
            return {"ranked": self.tools.rerank(state["search"])}

    def _plan(self, state: _Memory) -> _Memory:
        with telemetry.step("plan"):
            selection = self.tools.plan(
                state["parsed"], state["search"], state["ranked"], state["focus"]
            )
            return {"selected": selection}

    def _call(self, state: _Memory, runtime: Runtime[_Run]) -> _Memory:
        with telemetry.step("graph") as span:
            runtime.context.check("graph")
            try:
                result = self.tools.call(state["parsed"], state["search"], state["selected"])
            except (OSError, HTTPException):
                span.outcome("fallback")
                return {"incomplete": True}
            return {"result": result}

    def _verify(self, state: _Memory) -> _Memory:
        with telemetry.step("verify") as span:
            if state["incomplete"]:
                return {"focus": None}
            gap = self.tools.verify(
                state["parsed"], state["search"], state["selected"], state["result"]
            )
            if gap is not None:
                if gap != "WRITES" or state["rounds"] == 2:
                    span.outcome("fallback")
                    return {"focus": None, "incomplete": True}
                span.outcome("retry")
            return {
                "focus": gap,
                "verified": (state["search"], state["ranked"], state["result"]),
            }

    def _decide(self, state: _Memory, runtime: Runtime[_Run]) -> _Memory:
        with telemetry.step("decide"):
            runtime.context.check("decide")
            # A failed second lookup must not discard a proven first-round violation.
            if "verified" in state:
                raw = self.tools.decide(state["parsed"], *state["verified"])
                if state["incomplete"] and raw["verdict"] != "BLOCK":
                    raw = _incomplete(state["parsed"])
            else:
                raw = _incomplete(state["parsed"])
            template = report(runtime.context.job.id, raw, self.tools.reviewer.manifest)
            prompt = (
                prepare(template, visible_roles=state["parsed"].projection.visible_roles)
                if self.generate is not None and not state["incomplete"]
                else None
            )
            return {"raw": raw, "template": template, "prompt": prompt}

    def _explain(self, state: _Memory, runtime: Runtime[_Run]) -> _Memory:
        runtime.context.check("explain")
        prompt = state["prompt"]
        # Reserve time for authorization and guard. Never retry generation.
        remaining = min(30.0, runtime.context.deadline - time.monotonic() - 2)
        if self.generate is None or prompt is None or remaining <= 0:
            return {"draft": None}
        with telemetry.step("generate") as span:
            try:
                draft = self.generate(prompt, remaining)
            except (OSError, HTTPException, ValueError):
                draft = None
            if draft is None:
                span.outcome("fallback")
            return {"draft": draft}

    def _guard(self, state: _Memory, runtime: Runtime[_Run]) -> _Memory:
        with telemetry.step("guard") as span:
            runtime.context.check("guard")
            public = render(
                state["template"],
                state.get("draft"),
                visible_roles=state["parsed"].projection.visible_roles,
            )
            if state["prompt"] is not None and public["explanation_mode"] == "TEMPLATE":
                span.outcome("fallback")
            return {"public": with_context(public, state["raw"])}
