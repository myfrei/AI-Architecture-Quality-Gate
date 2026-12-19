"""Build the public Report from the checked, internal project result."""

import re
from typing import Any
from uuid import UUID

from archguard.ingest.config import MAX_FACTS
from archguard.ingest.models import valid_box
from archguard.policy.cdc import is_table_name
from archguard.policy.patch import is_safe_path
from archguard.projects.package import EXTRACTORS, Project

_RULES = {"CDC-01": "adr-cdc", "DB-01": "ownership", "WS-01": "sockets"}
_EDGES = ("CAPTURED_BY", "PUBLISHES", "CONSUMED_BY", "WRITES")
_ERROR = "INVALID_REPORT"


def _expect(condition: object) -> None:
    if not condition:
        raise ValueError(_ERROR)


def _positive(value: object) -> bool:
    return type(value) is int and value > 0


def _source(ref: dict[str, Any], scope: str, project: Project) -> dict[str, Any]:
    document = ref["document"]
    _expect(document in {EXTRACTORS[s["extractor"]] for s in project.visible(scope).values()})
    for key in ("id", "assertion_id"):
        _expect(str(UUID(ref[key])) == ref[key])
    _expect(_positive(ref["revision"]) and _positive(ref["page"]))
    _expect(isinstance(ref["bbox"], list) and valid_box(tuple(ref["bbox"])))
    return {
        "id": ref["id"],
        "document": document,
        "revision": ref["revision"],
        "page": ref["page"],
        "bbox": list(ref["bbox"]),
    }


def _path(project: Project, item: dict[str, Any], deltas: list[dict[str, Any]]) -> list[str]:
    path, edges = item["path"], item["edges"]
    _expect(isinstance(path, list) and len(path) == 5)
    _expect(all(re.fullmatch(r"[a-zA-Z0-9_.-]{1,128}", node) for node in path))
    _expect(path[0] == path[-1] == item["table"] and is_table_name(path[0]))
    _expect(project.binding(item["file"]) == ("CDC-01", path[1]))
    _expect(isinstance(edges, list) and len(edges) == 4)
    for index, edge in enumerate(edges):
        _expect(edge["type"] == _EDGES[index])
        _expect(edge["from"] == path[index] and edge["to"] == path[index + 1])
    capture, publish, consume, write = edges
    for edge in (capture, publish):
        _expect(edge["file"] == item["file"] and _positive(edge["line"]))
        _expect(type(edge["added"]) is bool)
    _expect(any(e["added"] and e["line"] == item["line"] for e in (capture, publish)))
    (delta,) = [d for d in deltas if d["connector"] == path[1]]
    _expect(delta["topic_after"] == path[2] and path[0] not in delta["removed"])
    _expect(capture["added"] == (path[0] in delta["added"]))
    _expect(publish["added"] == (delta["topic_before"] != delta["topic_after"]))
    documents = {s["assertion_id"]: s["document"] for s in item["sources"]}
    _expect(documents.get(consume["assertion_id"]) == "connector-table")
    _expect(documents.get(write["assertion_id"]) == "delivery-flow")
    return list(path)


def _team_reason(item: dict[str, Any]) -> str:
    # Never carry free-form explanations from a richer projection into a team response.
    if item.get("rule") == "WS-01":
        return "Сервис открывает клиентский маршрут WebSocket в обход разрешённого шлюза."
    if item.get("rule") in ("CDC-01", "DB-01"):
        table = item["table"]
        _expect(is_table_name(table))
        target = f" {table}" if len(table) <= 128 else ""
        if item["rule"] == "CDC-01":
            return f"В область захвата добавлена таблица{target} вне разрешённого списка."
        return f"Сервис начинает изменять таблицу{target}, принадлежащую другому сервису."
    return "Для этого типа изменения требуется ревью архитектора"


def _finding(
    project: Project, item: dict[str, Any], raw: dict[str, Any], evidence: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    scope = raw["scope"]
    file, reason = item["file"], item["reason"]
    _expect(is_safe_path(file) and _positive(item["line"]))
    _expect(
        isinstance(reason, str) and reason.isprintable() and reason.strip() and len(reason) <= 800
    )
    _expect(item["outcome"] in ("VIOLATION", "UNCERTAIN"))
    _expect(isinstance(item["sources"], list) and len(item["sources"]) <= MAX_FACTS)
    sources = []
    for ref in item["sources"]:
        _expect(ref == evidence[ref["id"]])
        sources.append(_source(ref, scope, project))
    _expect(len(sources) == len({s["id"] for s in sources}))
    documents = {s["document"] for s in sources}
    _expect(file in project.files)
    binding = project.binding(file)
    expected_rule = binding[0] if binding else ""
    allowed = {
        "CDC-01": {"adr-cdc", "connector-table", "delivery-flow"},
        "DB-01": {"ownership"},
        "WS-01": {"sockets"},
    }
    _expect(documents <= allowed.get(expected_rule, set()))

    public = {
        "outcome": item["outcome"],
        "file": file,
        "line": item["line"],
        "sources": sources,
        "reason": _team_reason(item) if scope == "TEAM" else reason,
    }
    if item["outcome"] == "VIOLATION":
        _expect(item["rule"] == expected_rule and _RULES[expected_rule] in documents)
        public["rule"] = expected_rule
    else:
        _expect("rule" not in item)
    if "path" in item or "edges" in item:
        _expect(scope == "FULL" and raw["capture_cycle"] == "PRESENT")
        public["path"] = _path(project, item, raw["deltas"])
    return public


def report(review_id: UUID, raw: dict[str, Any], project: Project) -> dict[str, Any]:
    """Fail closed on inconsistent evidence. Emit only fields allowed by the HTTP contract."""
    try:
        scope = raw["scope"]
        _expect(
            isinstance(review_id, UUID)
            and scope in ("TEAM", "FULL")
            and raw["project_id"] == project.project_id
            and raw["base_sha"] == project.base_sha
        )
        _expect(re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", raw["head_sha"]))
        _expect(re.fullmatch(r"[a-zA-Z0-9._-]{1,80}", raw["revision"]))
        refs = raw["evidence"]
        _expect(isinstance(refs, list) and len(refs) <= MAX_FACTS)
        for ref in refs:
            _source(ref, scope, project)
        evidence = {r["id"]: r for r in refs}
        _expect(len(refs) == len(evidence) == len({r["assertion_id"] for r in refs}))
        _expect(isinstance(raw["findings"], list))
        findings = [_finding(project, f, raw, evidence) for f in raw["findings"]]
        violation = any(f["outcome"] == "VIOLATION" for f in findings)
        verdict = "BLOCK" if violation else "REVIEW" if findings else "PASS"
        _expect(raw["verdict"] == verdict)
        result = {
            "review_id": str(review_id),
            "status": "DONE",
            "scope": scope,
            "revision": raw["revision"],
            "head_sha": raw["head_sha"],
            "verdict": verdict,
            "findings": findings,
            "explanation_mode": "TEMPLATE",
        }
        if "capture_cycle" in raw:
            state = raw["capture_cycle"]
            _expect(scope == "FULL" and state in ("PRESENT", "ABSENT", "UNKNOWN"))
            _expect((state == "PRESENT") == any("path" in f for f in findings))
            _expect(state == "ABSENT" or verdict != "PASS")
            result["capture_cycle"] = state
        return result
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        raise ValueError(_ERROR) from None
