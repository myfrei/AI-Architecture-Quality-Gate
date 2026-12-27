from dataclasses import dataclass
from typing import Literal

Verdict = Literal["PASS", "REVIEW", "BLOCK"]


class InvalidInput(ValueError):
    """The input cannot be verified. No policy verdict may be issued."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class FileChange:
    path: str
    before: str
    after: str
    added_lines: tuple[int, ...]
    removed_lines: tuple[int, ...]

    def target_line(self, preferred: int | None = None) -> int:
        """Anchor diagnostics in the resulting file, including deletion-only hunks."""
        if preferred is not None and preferred in self.added_lines:
            return preferred
        if self.added_lines:
            return self.added_lines[0]
        return min(next(iter(self.removed_lines), 1), self.after.count("\n") + 1)


@dataclass(frozen=True, slots=True)
class CapturePolicy:
    connector: str
    allowed_tables: frozenset[str]
    source: str


@dataclass(frozen=True, slots=True)
class CaptureDelta:
    connector: str
    added: tuple[str, ...]
    removed: tuple[str, ...]
    topic_before: str
    topic_after: str


@dataclass(frozen=True, slots=True)
class Finding:
    outcome: Literal["VIOLATION", "UNCERTAIN"]
    file: str
    line: int
    reason: str
    rule: str | None = None
    source: str | None = None
    table: str | None = None
    route: str | None = None


@dataclass(frozen=True, slots=True)
class PolicyResult:
    project_id: str
    base_sha: str
    head_sha: str
    verdict: Verdict
    deltas: tuple[CaptureDelta, ...]
    findings: tuple[Finding, ...]
