import re
from collections.abc import Mapping
from typing import Protocol

from .cdc import CONNECTOR_PATH, evaluate_cdc
from .manifest import TrustedManifest, manifest_sha
from .models import CaptureDelta, FileChange, Finding, InvalidInput, PolicyResult, Verdict
from .patch import apply_patch

_REQUEST_FIELDS = {"project_id", "base_sha", "head_sha", "task", "diff"}
_SHA256 = re.compile(r"[0-9a-f]{64}")


def _request(data: object) -> dict[str, str]:
    if not isinstance(data, dict) or data.keys() != _REQUEST_FIELDS:
        raise InvalidInput("INVALID_REQUEST")
    fields = dict(data)
    if not all(isinstance(value, str) for value in fields.values()):
        raise InvalidInput("INVALID_REQUEST")
    task = fields["task"]
    if (
        not 1 <= len(task) <= 2000
        or not task.strip()
        or "\x00" in task
        or not _SHA256.fullmatch(fields["base_sha"])
        or not _SHA256.fullmatch(fields["head_sha"])
    ):
        raise InvalidInput("INVALID_REQUEST")
    try:
        task.encode("utf-8")
    except UnicodeEncodeError:
        raise InvalidInput("INVALID_REQUEST") from None
    return fields


class Base(Protocol):
    @property
    def project_id(self) -> str: ...
    @property
    def base_files(self) -> Mapping[str, str]: ...
    @property
    def base_sha(self) -> str: ...


def verify_request(
    manifest: Base, request: object
) -> tuple[dict[str, str], tuple[FileChange, ...]]:
    """Verify the entire patch before applying any rule. Does not read the filesystem."""
    fields = _request(request)
    if fields["project_id"] != manifest.project_id:
        raise InvalidInput("PROJECT_MISMATCH")
    if fields["base_sha"] != manifest.base_sha:
        raise InvalidInput("BASE_MISMATCH")

    changes = apply_patch(manifest.base_files, fields["diff"])
    head = dict(manifest.base_files)
    head.update((change.path, change.after) for change in changes)
    head_sha = manifest_sha(head)
    if head_sha == manifest.base_sha or head_sha != fields["head_sha"]:
        raise InvalidInput("HEAD_MISMATCH")
    return fields, tuple(sorted(changes, key=lambda change: change.path))


def evaluate(manifest: TrustedManifest, request: object) -> PolicyResult:
    fields, changes = verify_request(manifest, request)

    findings: list[Finding] = []
    deltas: list[CaptureDelta] = []
    for change in changes:
        if not CONNECTOR_PATH.fullmatch(change.path):
            findings.append(
                Finding(
                    "UNCERTAIN",
                    change.path,
                    change.target_line(),
                    "Для этого типа изменения требуется отдельная проверка.",
                )
            )
            continue
        delta, issues = evaluate_cdc(change, manifest.policy)
        findings.extend(issues)
        if delta is not None:
            deltas.append(delta)

    verdict: Verdict
    if any(f.outcome == "VIOLATION" for f in findings):
        verdict = "BLOCK"
    elif findings:
        verdict = "REVIEW"
    else:
        verdict = "PASS"
    return PolicyResult(
        manifest.project_id,
        manifest.base_sha,
        fields["head_sha"],
        verdict,
        tuple(deltas),
        tuple(findings),
    )
