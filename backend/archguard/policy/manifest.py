import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from .cdc import CONNECTOR_PATH, is_table_name
from .models import CapturePolicy, InvalidInput
from .patch import is_safe_path

_SOURCE = re.compile(r"[a-zA-Z0-9._-]{1,80}@[1-9][0-9]{0,8}#p[1-9][0-9]{0,5}\.[1-9][0-9]{0,5}")
MAX_MANIFEST_BYTES = 4 * 1024 * 1024


def manifest_sha(files: Mapping[str, str]) -> str:
    """SHA-256 of the canonical file map, independent of dictionary order."""
    canonical = json.dumps(dict(files), sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("ascii")).hexdigest()


def _validate_files(files: Mapping[str, str]) -> None:
    if not files:
        raise InvalidInput("INVALID_MANIFEST")
    remaining = MAX_MANIFEST_BYTES
    for path, body in files.items():
        if not is_safe_path(path) or not isinstance(body, str) or "\x00" in body or "\r" in body:
            raise InvalidInput("INVALID_MANIFEST")
        try:
            remaining -= len(path) + len(body.encode("utf-8"))
        except UnicodeEncodeError:
            raise InvalidInput("INVALID_MANIFEST") from None
        if remaining < 0:
            raise InvalidInput("INVALID_MANIFEST")


@dataclass(frozen=True, slots=True)
class TrustedManifest:
    """Built from operator-controlled data only, before reading any review request."""

    project_id: str
    base_files: Mapping[str, str] = field(repr=False)
    policy: CapturePolicy
    base_sha: str = field(init=False)

    def __post_init__(self) -> None:
        if not isinstance(self.project_id, str) or not re.fullmatch(
            r"[a-zA-Z0-9._-]{1,80}", self.project_id
        ):
            raise InvalidInput("INVALID_MANIFEST")
        files = dict(self.base_files)
        _validate_files(files)
        rule = self.policy
        if (
            not isinstance(rule.connector, str)
            or not CONNECTOR_PATH.fullmatch(f"cdc/{rule.connector}.json")
            or f"cdc/{rule.connector}.json" not in files
            or not isinstance(rule.source, str)
            or not _SOURCE.fullmatch(rule.source)
            or not isinstance(rule.allowed_tables, frozenset)
            or not rule.allowed_tables
            or not all(isinstance(t, str) and is_table_name(t) for t in rule.allowed_tables)
        ):
            raise InvalidInput("INVALID_MANIFEST")
        object.__setattr__(self, "base_files", MappingProxyType(files))
        object.__setattr__(self, "base_sha", manifest_sha(files))

    @classmethod
    def from_dict(cls, data: object) -> "TrustedManifest":
        if not isinstance(data, dict) or data.keys() != {"project_id", "base_files", "policy"}:
            raise InvalidInput("INVALID_MANIFEST")
        rule = data["policy"]
        if not isinstance(rule, dict) or rule.keys() != {"connector", "allowed_tables", "source"}:
            raise InvalidInput("INVALID_MANIFEST")
        tables = rule["allowed_tables"]
        if (
            not isinstance(data["base_files"], dict)
            or not isinstance(tables, list)
            or not all(isinstance(t, str) for t in tables)
            or len(set(tables)) != len(tables)
        ):
            raise InvalidInput("INVALID_MANIFEST")
        policy = CapturePolicy(rule["connector"], frozenset(tables), rule["source"])
        return cls(data["project_id"], data["base_files"], policy)
