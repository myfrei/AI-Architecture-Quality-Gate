"""Compare capture paths in memory. Semantic proximity is never a rule or an edge."""

from dataclasses import asdict
from typing import Any

from archguard.policy.cdc import evaluate_cdc, read_capture
from archguard.policy.models import CaptureDelta, FileChange, Finding
from archguard.projects.package import Project

from .changes import analyze_service
from .models import Fact, Projection, Routes


def _cycle(
    change: FileChange, delta: CaptureDelta, view: Projection, routes: Routes
) -> tuple[str, dict[str, Any], tuple[Fact, ...]]:
    after = read_capture(change.after)
    facts = {f.id: f for f in view.facts}
    for subscribed, written in routes.paths:
        c, w = facts[subscribed], facts[written]
        if c.subject != delta.topic_after or c.object != w.subject or w.object not in after.tables:
            continue
        new_capture = w.object in delta.added
        new_topic = delta.topic_before != delta.topic_after
        if not new_capture and not new_topic:
            continue
        # The topic and captured table come from the verified file, never from a graph write.
        path = [w.object, delta.connector, c.subject, c.object, w.object]
        edges: list[dict[str, Any]] = [
            {
                "type": "CAPTURED_BY",
                "file": change.path,
                "line": after.tables[w.object],
                "added": new_capture,
            },
            {
                "type": "PUBLISHES",
                "file": change.path,
                "line": after.topic_line,
                "added": new_topic,
            },
            {"type": "CONSUMED_BY", "assertion_id": c.id},
            {"type": "WRITES", "assertion_id": w.id},
        ]
        for n, edge in enumerate(edges):
            edge.update({"from": path[n], "to": path[n + 1]})
        return "PRESENT", {"path": path, "edges": edges}, (c, w)
    if not routes.complete:
        return "UNKNOWN", {}, ()
    relevant = tuple(c for c in view.document("connector-table") if c.subject == delta.topic_after)
    consumers = {c.object for c in relevant}
    writes = tuple(w for w in view.document("delivery-flow") if w.subject in consumers)
    return "ABSENT", {}, relevant + writes


def _confirmed_rule(view: Projection, manifest: Project) -> tuple[Fact, ...]:
    rules = view.document("adr-cdc")
    if len(rules) != 1:
        return ()
    rule = rules[0]
    policy = manifest.capture
    if policy is None:
        return ()
    if (
        rule.subject != "CDC-01"
        or rule.object != policy.connector
        or {rule.qualifier} != policy.allowed_tables
        or not policy.source.startswith(
            f"{manifest.roles['adr-cdc']}@{rule.revision}#p{rule.page}."
        )
        or not rule.text.startswith(
            (policy.source.rsplit(".", 1)[1] + ".", policy.source.rsplit(".", 1)[1] + ")")
        )
    ):
        return ()
    return rules


def resolve_documents(report: dict[str, Any], project: Project) -> dict[str, Any]:
    """Translate internal roles once, after reasoning and validation, at each exit."""
    keys = project.roles

    def resolve(refs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [{**ref, "document": keys[ref["document"]]} for ref in refs]

    result = dict(report)
    result["findings"] = [
        {**item, "sources": resolve(item["sources"])} for item in report["findings"]
    ]
    for field in ("evidence", "context"):
        if field in report:
            result[field] = resolve(report[field])
    return result


def analyze(
    manifest: Project,
    fields: dict[str, str],
    changes: tuple[FileChange, ...],
    view: Projection,
    routes: Routes,
    ranked: list[str],
) -> dict[str, Any]:
    findings: list[dict[str, Any]] = []
    deltas = []
    cycles = []
    required: dict[str, Fact] = {}
    debt = []
    rules = _confirmed_rule(view, manifest)
    owner_rows = view.document("ownership")
    owners = {
        r.object: tuple(f.subject for f in owner_rows if f.object == r.object) for r in owner_rows
    }
    sockets = view.document("sockets")
    gateway = sockets[0].object if len(sockets) == 1 and sockets[0].expected == 1 else None
    for change in changes:
        location = change.target_line()
        refs: tuple[Fact, ...] = ()
        path: dict[str, Any] = {}
        binding = manifest.binding(change.path)
        policy = manifest.capture
        if (
            binding
            and binding[0] == "CDC-01"
            and policy is not None
            and "adr-cdc" in view.visible_roles
        ):
            connector = binding[1]
            delta, items = evaluate_cdc(change, policy, connector=connector)
            issues = list(items)
            if connector == policy.connector:
                refs = rules
                if not refs:
                    issues = [
                        Finding(
                            "UNCERTAIN",
                            change.path,
                            location,
                            "Нет подтверждённого основания CDC-01 для этой редакции.",
                        )
                    ]
                if delta and refs:
                    old = set(read_capture(change.before).tables) - policy.allowed_tables
                    for table in sorted(old - set(delta.removed)):
                        debt.append({"file": change.path, "table": table, "rule": "CDC-01"})
            if delta:
                deltas.append(asdict(delta))
            if view.scope == "FULL":
                state = "UNKNOWN"
                if delta:
                    state, path, proof = _cycle(change, delta, view, routes)
                    refs += proof
                cycles.append(state)
                if state == "PRESENT" and not any(
                    i.outcome == "VIOLATION" and i.table == path["path"][0] for i in issues
                ):
                    edge = next(e for e in path["edges"] if e.get("added"))
                    issues.append(
                        Finding(
                            "UNCERTAIN",
                            change.path,
                            edge["line"],
                            "Новый обратный путь доставки требует ревью.",
                            table=path["path"][0],
                        )
                    )
                elif state == "UNKNOWN" and not any(i.outcome == "UNCERTAIN" for i in issues):
                    issues.append(
                        Finding(
                            "UNCERTAIN",
                            change.path,
                            location,
                            "Для проверки обратного пути недостаточно подтверждённых данных.",
                        )
                    )
        else:
            service = analyze_service(
                change,
                binding=binding,
                parser=manifest.files.get(change.path, {}).get("parser", ""),
                owners=owners,
                gateway=gateway,
                visible=bool(
                    binding
                    and {"DB-01": "ownership", "WS-01": "sockets"}.get(binding[0])
                    in view.visible_roles
                ),
            )
            issues = list(service.findings)
            refs = tuple(f for f in owner_rows if f.object in service.owner_tables)
            if service.uses_socket_rule:
                refs += sockets
        required.update({fact.chunk_id: fact for fact in refs})
        for item in issues:
            finding = {k: v for k, v in asdict(item).items() if v is not None and k != "source"}
            if path and item.table == path["path"][0]:
                finding.update(path)
                finding["reason"] += (
                    " Обнаружен новый обратный путь доставки. Повторная обработка зависит от поведения потребителя."
                )
            finding["sources"] = [fact.reference() for fact in refs]
            findings.append(finding)

    violation = any(f["outcome"] == "VIOLATION" for f in findings)
    report: dict[str, Any] = {
        "project_id": manifest.project_id,
        "base_sha": fields["base_sha"],
        "head_sha": fields["head_sha"],
        "scope": view.scope,
        "revision": view.revision,
        "verdict": "BLOCK" if violation else "REVIEW" if findings else "PASS",
        "findings": findings,
        "deltas": deltas,
        "existing": debt,
        "evidence": [f.reference() for f in required.values()],
    }
    if cycles:
        report["capture_cycle"] = next(
            status for status in ("PRESENT", "UNKNOWN", "ABSENT") if status in cycles
        )
    # Anchor facts are retained even when the cross-encoder ranks other text higher.
    by_id = {f.chunk_id: f for f in view.facts}
    report["context"] = [
        {**by_id[key].reference(), "text": by_id[key].text}
        for key in dict.fromkeys(ranked)
        if key in by_id and key not in required
    ][:4]
    return report
