"""Private data crossing the lease boundary. Never persist a prompt or model draft."""

from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

JOB_SECONDS = 90


@dataclass(frozen=True, slots=True)
class Job:
    id: UUID
    attempt: int
    subject_id: UUID
    scope_id: UUID
    scope: str
    epoch: int
    projection_id: UUID
    approval_hash: str
    body: dict[str, str] = field(repr=False)
    snapshot_id: UUID
    rule_hash: str
    project_id: str
    package_version: str
    traceparent: str | None = field(default=None, repr=False)
    queue_seconds: float = 0.0


@dataclass(frozen=True, slots=True)
class Step:
    name: str
    tool: str | None = None


@dataclass(frozen=True, slots=True)
class Outcome:
    raw: dict[str, Any] = field(repr=False)
    public: dict[str, Any] = field(repr=False)
    steps: tuple[Step, ...]
