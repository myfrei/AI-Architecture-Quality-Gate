"""An opt-in, fixed vocabulary for operational telemetry. Never record business data."""

from __future__ import annotations

import math
import os
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ._monitor import Monitor

STEPS = frozenset(
    {
        "authorize",
        "parse",
        "retrieve",
        "rerank",
        "plan",
        "graph",
        "verify",
        "decide",
        "generate",
        "guard",
    }
)
RESULTS = ("done", "stale", "failed", "lost")
ADMISSIONS = ("accepted", "replayed", "rejected", "error")
_monitor: Monitor | None = None


def start(service: str) -> None:
    """Only invoked by the two server entry points, never by the CLI or imports."""
    global _monitor
    if os.getenv("ARCHGUARD_TELEMETRY") == "local" and _monitor is None:
        from ._monitor import Monitor

        _monitor = Monitor(service)
        _monitor.serve()


@dataclass(slots=True)
class Span:
    result: str
    allowed: tuple[str, ...]
    parent: str | None = None
    replay: bool = False

    def outcome(self, value: str) -> None:
        if value in self.allowed:
            self.result = value

    def http_status(self, status: int) -> None:
        if status in {200, 202}:
            self.outcome("replayed" if self.replay else "accepted")
        elif 400 <= status < 500:
            self.outcome("rejected")


_admission: ContextVar[Span | None] = ContextVar("archguard_admission", default=None)
_attempt: ContextVar[int] = ContextVar("archguard_attempt", default=0)


def replayed() -> None:
    # The SQL transaction runs in a thread with a copy of the request context.
    state = _admission.get()
    if state is not None:
        state.replay = True


@contextmanager
def admission(trace_id: int) -> Iterator[Span]:
    state = Span("error", ADMISSIONS)
    if _monitor is None:
        yield state
        return
    token = _admission.set(state)
    try:
        with _monitor.interval("review", state, trace_id=trace_id):
            yield state
    finally:
        _admission.reset(token)


def _delay(seconds: float) -> float:
    return seconds if math.isfinite(seconds) and seconds >= 0 else 0.0


def discard(parent: str | None, attempt: int, queue_seconds: float, outcome: str) -> None:
    if _monitor is not None:
        state = Span("failed", ("stale", "failed"))
        state.outcome(outcome)
        _monitor.queue(parent, attempt, _delay(queue_seconds), state.result)


@contextmanager
def execution(parent: str | None, attempt: int, queue_seconds: float) -> Iterator[Span]:
    state = Span("failed", RESULTS)
    if _monitor is None:
        yield state
        return
    token = _attempt.set(attempt)
    try:
        link = _monitor.queue(parent, attempt, _delay(queue_seconds), "ok")
        with _monitor.interval("execute", state, parent=link, attempt=attempt):
            yield state
    finally:
        _attempt.reset(token)


@contextmanager
def step(name: str) -> Iterator[Span]:
    state = Span("ok", ("ok", "error", "retry", "fallback"))
    if _monitor is None or name not in STEPS or not _attempt.get():
        yield state
        return
    with _monitor.interval(name, state, attempt=_attempt.get()):
        try:
            yield state
        except BaseException:
            state.outcome("error")
            raise


def tokens(count: int, seconds: float, *, measured: bool) -> None:
    if (
        _monitor is not None
        and _attempt.get()
        and type(count) is int
        and 0 < count <= 384
        and _delay(seconds)
    ):
        _monitor.tokens(count, seconds, "decode" if measured else "request")
