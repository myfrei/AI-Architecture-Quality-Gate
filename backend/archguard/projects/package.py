"""Portable, data-only project packages. No database or decoder imports."""

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from archguard.ingest.config import MAX_BYTES
from archguard.ingest.models import digest
from archguard.json_input import STRICT_JSON
from archguard.policy import manifest_sha
from archguard.policy.cdc import is_table_name
from archguard.policy.engine import verify_request
from archguard.policy.manifest import MAX_MANIFEST_BYTES, _validate_files
from archguard.policy.models import CapturePolicy
from archguard.policy.patch import is_safe_path

# A role is internal to the engine. Document keys belong to a project.
EXTRACTORS = {
    "ownership.pdf.v1": "ownership",
    "websocket.png.v1": "sockets",
    "capture.png.v1": "adr-cdc",
    "consumers.pdf.v1": "connector-table",
    "writes.png.v1": "delivery-flow",
}
RULES = {
    "ownership.write.v1": ("DB-01", "sql.update.v1", ("ownership",)),
    "ownership.write.v2": ("DB-01", "sql.update.v2", ("ownership",)),
    "websocket.gateway.v1": ("WS-01", "websocket.json.v1", ("sockets",)),
    "cdc.capture.v1": ("CDC-01", "cdc.json.v1", ("adr-cdc", "connector-table", "delivery-flow")),
}
ID = r"[a-z][a-z0-9_-]{0,62}"
Row = dict[str, Any]


def _check(condition: bool, code: str) -> None:
    if not condition:
        raise ValueError(code)


def _text(value: object, pattern: str = r"[^\x00-\x1f\x7f]{1,120}") -> str:
    if not isinstance(value, str) or not value.strip() or not re.fullmatch(pattern, value):
        raise ValueError("INVALID_FIELD")
    value.encode("utf-8")
    return value


def _fields(row: object, keys: str) -> Row:
    if not isinstance(row, dict) or row.keys() != set(keys.split()):
        raise ValueError("INVALID_FIELDS")
    return row


def _index(rows: Any, key: str, limit: int) -> dict[str, Row]:
    if not isinstance(rows, list) or not 1 <= len(rows) <= limit:
        raise ValueError("INVALID_LIST")
    index = {}
    for item in rows:
        if not isinstance(item, dict):
            raise ValueError("INVALID_ITEM")
        name = _text(item.get(key), r"[A-Za-z0-9._/-]{1,256}")
        _check(name not in index, "DUPLICATE_ID")
        index[name] = item
    return index


@dataclass(frozen=True)
class Project:
    config: Row
    base_files: dict[str, str]
    hashes: dict[str, str]
    examples: dict[str, dict[str, str]]

    @property
    def project_id(self) -> str:
        return str(self.config["project_id"])

    @property
    def base_sha(self) -> str:
        return manifest_sha(self.base_files)

    @property
    def rules_sha(self) -> str:
        return digest(self.config["rules"])

    @property
    def version(self) -> str:
        return digest([self.config, self.base_sha, self.hashes, self.examples])

    @property
    def files(self) -> dict[str, Row]:
        return _index(self.config["files"], "path", 1000)

    @property
    def sources(self) -> dict[str, Row]:
        return _index(self.config["sources"], "key", len(EXTRACTORS))

    @property
    def roles(self) -> dict[str, str]:
        return {EXTRACTORS[v["extractor"]]: k for k, v in self.sources.items()}

    @property
    def policy(self) -> Row:
        for rule in self.config["rules"]:
            if rule["id"] == "CDC-01":
                return dict(rule["parameters"])
        return {}

    @property
    def capture(self) -> CapturePolicy | None:
        args = self.policy
        return (
            CapturePolicy(args["connector"], frozenset(args["allowed_tables"]), args["source"])
            if args
            else None
        )

    def binding(self, path: str) -> tuple[str, str] | None:
        file = self.files.get(path)
        if file:
            for rule in self.config["rules"]:
                code, parser, _ = RULES[rule["type"]]
                if parser == file["parser"]:
                    return code, file["service"]
        return None

    def visible(self, scope: str) -> dict[str, Row]:
        return {k: v for k, v in self.sources.items() if scope == "FULL" or v["scope"] == "TEAM"}

    def validate(self) -> None:
        files, sources = validate_config(self.config)
        _check(
            self.base_files.keys() == files.keys() and self.hashes.keys() == sources.keys(),
            "MISSING_FILE",
        )
        _validate_files(self.base_files)
        for sha in self.hashes.values():
            _text(sha, r"[a-f0-9]{64}")
        _check(isinstance(self.examples, dict) and len(self.examples) <= 100, "INVALID_EXAMPLES")
        for code, request in self.examples.items():
            _text(code, r"[A-Za-z0-9_-]{1,40}")
            _check(code != "local", "RESERVED_ID")
            verify_request(self, request)
        catalog = self.config.get("catalog", {})
        _check(
            isinstance(catalog, dict) and catalog.keys() <= self.examples.keys(), "INVALID_CATALOG"
        )
        for code, meta in catalog.items():
            _check(
                isinstance(meta, dict) and meta.keys() in ({"title"}, {"title", "compare"}),
                "INVALID_CATALOG",
            )
            _text(meta["title"])
            if "compare" in meta:
                _check(
                    _text(meta["compare"]) in self.examples and code != meta["compare"],
                    "INVALID_COMPARISON",
                )


def validate_config(config: Row) -> tuple[dict[str, Row], dict[str, Row]]:
    optional = " catalog" if isinstance(config, dict) and "catalog" in config else ""
    _fields(config, "schema_version project_id display_name files sources rules" + optional)
    _check(
        type(config["schema_version"]) is int and config["schema_version"] == 1, "INVALID_VERSION"
    )
    _text(config["project_id"], ID)
    _text(config["display_name"])
    files = _index(config["files"], "path", 1000)
    sources = _index(config["sources"], "key", len(EXTRACTORS))
    rules = _index(config["rules"], "id", len(RULES))
    paths: set[str] = set()
    for path, file in files.items():
        _fields(file, "path parser service")
        _text(file["service"], ID)
        _check(_text(file["parser"]) in {v[1] for v in RULES.values()}, "UNKNOWN_PARSER")
        _check(is_safe_path(path) and path.lower() not in paths, "INVALID_PATH")
        paths.add(path.lower())
    paths.clear()
    roles = {}
    for key, source in sources.items():
        _text(key, ID)
        _fields(source, "key file title scope extractor")
        _text(source["title"])
        _check(source["scope"] in ("TEAM", "FULL"), "INVALID_SCOPE")
        extractor = _text(source["extractor"])
        _check(extractor in EXTRACTORS and EXTRACTORS[extractor] not in roles, "INVALID_EXTRACTOR")
        name = source["file"]
        _check(
            is_safe_path(name)
            and name.startswith("sources/")
            and name.lower() not in paths
            and name.endswith("." + extractor.split(".")[1]),
            "INVALID_SOURCE_PATH",
        )
        roles[EXTRACTORS[extractor]] = key
        paths.add(name.lower())
    required: set[str] = set()
    for code, rule in rules.items():
        kind = _text(rule.get("type"))
        _check(kind in RULES, "UNKNOWN_RULE")
        expected, parser, needs = RULES[kind]
        _fields(rule, "id type bindings" + (" parameters" if expected == "CDC-01" else ""))
        _check(
            code == expected and any(v["parser"] == parser for v in files.values()),
            "INCOMPATIBLE_RULE",
        )
        _check(
            all(role in roles for role in needs)
            and rule["bindings"] == {k: roles[k] for k in needs},
            "INVALID_BINDING",
        )
        required.update(needs)
        if code == "CDC-01":
            args = _fields(rule["parameters"], "connector allowed_tables source")
            connector = _text(args["connector"], ID)
            tables = args["allowed_tables"]
            _check(
                isinstance(tables, list)
                and len(tables) == 1
                and is_table_name(_text(tables[0]))
                and sum(v["parser"] == parser and v["service"] == connector for v in files.values())
                == 1,
                "INVALID_CAPTURE",
            )
            _text(
                args["source"],
                re.escape(roles["adr-cdc"]) + r"@[1-9]\d{0,8}#p[1-9]\d{0,5}\.[1-9]\d{0,5}",
            )
    _check(roles.keys() == required, "UNUSED_SOURCE")
    return files, sources


def _read(root: Path, name: str, limit: int) -> bytes:
    path = root
    for part in name.split("/"):
        path = path / part
        _check(not path.is_symlink(), "PACKAGE_LINK")
    _check(path.is_file() and 0 < path.stat().st_size <= limit, "INVALID_FILE")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    _check(0 < len(data) <= limit, "INVALID_FILE")
    return data


def load(root: Path) -> tuple[Project, dict[str, bytes]]:
    _check(root.is_dir() and not root.is_symlink(), "INVALID_DIRECTORY")
    config = STRICT_JSON.decode(_read(root, "project.json", 512 * 1024).decode())
    files, sources = validate_config(config)
    base = {}
    left = MAX_MANIFEST_BYTES
    for name in files:
        raw = _read(root, "base/" + name, left)
        base[name] = raw.decode()
        left -= len(raw) + len(name)
    documents = {}
    for key, item in sources.items():
        raw = _read(root, item["file"], MAX_BYTES)
        magic = b"%PDF-" if item["file"].endswith(".pdf") else b"\x89PNG\r\n\x1a\n"
        _check(raw.startswith(magic), "SOURCE_FORMAT")
        documents[key] = raw
    examples = {}
    if (root / "requests.json").exists() or (root / "requests.json").is_symlink():
        examples = STRICT_JSON.decode(_read(root, "requests.json", MAX_MANIFEST_BYTES).decode())
    project = Project(
        config, base, {k: hashlib.sha256(v).hexdigest() for k, v in documents.items()}, examples
    )
    project.validate()
    return project, documents


def effective(project: Project, scope: str) -> str:
    """Only dependencies observable by this scope may affect its revision."""
    if scope not in ("TEAM", "FULL"):
        raise ValueError("INVALID_SCOPE")
    visible = project.visible(scope)
    rules = []
    for rule in project.config["rules"]:
        bindings = {k: v for k, v in rule["bindings"].items() if v in visible}
        if not bindings:
            continue
        item = {**rule, "bindings": bindings}
        if "adr-cdc" not in bindings:
            item.pop("parameters", None)
        rules.append(item)
    return digest([project.project_id, project.base_sha, project.config["files"], rules, visible])
