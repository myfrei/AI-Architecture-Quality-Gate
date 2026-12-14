"""Measure the live Quiz gate, or recompute its metrics from de-identified rows."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import UUID, uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "backend")]

from examples.quiz.request import build, digest  # noqa: E402
from examples.quiz.score import (  # noqa: E402
    CASES,
    DOCUMENTS,
    EXAMPLES,
    FACTS,
    PATH,
    RELATIONS,
    TOPIC,
    UNKNOWN,
    fact_key,
    fixture_hash,
    labels,
    score,
    target_hash,
)
from infra.ingest import decode  # noqa: E402
from tests.api.check_api import FILES, Demo, check  # noqa: E402
from tests.api.check_lifecycle import container  # noqa: E402
from tests.retrieval import test_impact as fixture  # noqa: E402

from archguard.retrieval import graph  # noqa: E402

# Resolve only the handles issued for this run. The API hides internal proof IDs.
_REFERENCES = """
import json, sys
from archguard.ingest.database import connect
with connect('api') as db:
    rows = db.execute('''
        SELECT ref.review_id::text, ref.id::text, e.assertion_id::text, e.chunk_id::text
          FROM review_reference ref
          JOIN active_evidence e USING (projection_id, assertion_id, chunk_id)
         WHERE ref.review_id = ANY(%s::uuid[]) AND e.project_id='quiz' AND e.scope='FULL'
    ''', (json.load(sys.stdin),)).fetchall()
print(json.dumps(rows))
"""


def change_topic() -> dict[str, str]:
    """The P01 patch with both tables retained. Change only the post-image topic."""
    request = build("P01")
    path = "cdc/status.json"
    lines = request["diff"].splitlines(keepends=True)
    check(lines[-1].startswith("+{"), "Unexpected P01 layout")
    after = json.loads(lines[-1][1:])
    after["topic"] = "audit.events"
    value = json.dumps(after, separators=(",", ":"))
    base = json.loads((EXAMPLES / "quiz.json").read_text())["base_files"]
    return {
        **request,
        "diff": "".join([*lines[:-1], "+" + value + "\n"]),
        "head_sha": digest({**base, path: value}),
    }


def controls() -> dict[str, Any]:
    # Only the Neo4j wire result is substituted. Completeness, direction and policy
    # are evaluated by the same graph.routes and impact.analyze as the live gate.
    reverse = replace(fixture.WRITE, subject=fixture.WRITE.object, object=fixture.WRITE.subject)
    results = {}
    for key, writes in (("missing-write", ()), ("reversed-write", (reverse,))):
        view = replace(fixture.FULL, facts=(fixture.ADR, fixture.SUB, *writes))
        with patch.object(graph, "_read", return_value=[]):
            routes = graph.routes(view, ["notification.status"])
        raw = fixture.check("P01", view, routes)
        results[key] = {
            "verdict": raw["verdict"],
            "cycle": raw["capture_cycle"],
            "path": any("path" in f for f in raw["findings"]),
        }
    return results


def recognize() -> tuple[dict[str, Any], dict[str, Any]]:
    extraction = {}
    crops = {}
    for filename, (_, expected) in FILES.items():
        raw = (EXAMPLES / "sources" / filename).read_bytes()
        check(hashlib.sha256(raw).hexdigest() == expected, "Quiz source changed")
        doc = Path(filename).stem
        decoded = decode(doc, raw)
        aliases = []
        for candidate in decoded["candidates"]:
            fact = candidate["fact"]
            alias = fact_key(doc, fact)
            aliases.append(alias)
            crop = base64.b64decode(candidate["crop"], validate=True)
            crops[alias] = (fact["bbox"], hashlib.sha256(crop).digest())
        extraction[DOCUMENTS[doc]] = {
            "facts": sorted(aliases),
            "warnings": len(decoded["warnings"]),
        }
    return extraction, crops


def probe(project: str, service: str, program: str, data: object) -> Any:
    result = subprocess.run(
        ["docker", "exec", "-i", container(project, service), "python", "-c", program],
        input=json.dumps(data).encode(),
        timeout=120,
        capture_output=True,
    )
    check(result.returncode == 0, f"Cannot verify {service} proofs")
    return json.loads(result.stdout)


def compare_path(
    public: list[list[str]], replay: list[list[dict[str, Any]]], assertions: dict[str, str]
) -> dict[str, Any]:
    result = "none"
    if public or replay:
        result = "exact" if public == [PATH] and len(replay) == 1 else "unexpected"
    direction, proof = [], []
    for index, path in enumerate(replay):
        nodes = public[index] if index < len(public) else []
        for i, edge in enumerate(path):
            direction.append(
                i < len(RELATIONS)
                and edge["type"] == RELATIONS[i]
                and [edge["from"], edge["to"]] == PATH[i : i + 2] == nodes[i : i + 2]
            )
            if i < 2:
                proof.append(
                    edge.get("file") == "cdc/status.json"
                    and edge.get("line") == 1
                    and edge.get("added") == (i == 0)
                )
            else:
                proof.append(
                    i < 4
                    and assertions.get(edge.get("assertion_id", "")) == ("F02" if i == 2 else "F04")
                )
    return {"path": result, "edge_direction": direction, "edge_proof": proof}


def observation(
    demo: Demo,
    filename: str,
    report: dict[str, Any],
    decision: dict[str, Any],
    approved: dict[str, dict[str, Any]],
    links: dict[tuple[str, str], tuple[str, str]],
    crops: dict[str, Any],
) -> dict[str, Any]:
    fields = ("document", "page", "revision", "bbox")
    assertions = {}
    facts, citations = [], []
    for ref in decision["evidence"]:
        fact = approved.get(ref["assertion_id"])
        if fact and all(ref[k] == fact[k] for k in (*fields, "id")):
            alias = fact_key(fact["document"], fact)
            assertions[ref["assertion_id"]] = alias
            facts.append(alias)
        else:
            facts.append("unverified")
    findings = report["findings"]
    for item in findings:
        for source in item["sources"]:
            handle = str(UUID(source["id"]))
            aid, chunk = links.get((report["review_id"], handle), ("", ""))
            alias = assertions.get(aid, "unverified")
            fact = approved.get(aid)
            if (
                alias in FACTS
                and alias in crops
                and fact
                and fact["id"] == chunk
                and all(fact[key] == source[key] for key in fields)
            ):
                image = demo.call("A", "evidence/" + handle, (200, 404))
                if isinstance(image, bytes) and crops[alias] == (
                    source["bbox"],
                    hashlib.sha256(image).digest(),
                ):
                    citations.append(alias)
                    continue
            citations.append("unverified")
    rules = [item["rule"] for item in findings if "rule" in item]
    cycle = report.get("capture_cycle")
    check(report["verdict"] in {"BLOCK", "PASS", "REVIEW"}, "Unexpected outcome")
    check(cycle in {None, "PRESENT", "ABSENT", "UNKNOWN"}, "Unexpected cycle")
    check(set(rules) <= {"CDC-01", "DB-01", "WS-01"}, "Unexpected rule")
    return {
        "verdict": report["verdict"],
        "cycle": cycle,
        "rules": rules,
        "location_ok": all(f["file"] == filename and f["line"] == 1 for f in findings),
        "replay_matches": (
            decision["verdict"] == report["verdict"]
            and decision["cycle"] == cycle
            and decision["rules"] == rules
        ),
        "facts": sorted(facts),
        "citations": sorted(citations),
        **compare_path([f["path"] for f in findings if "path" in f], decision["paths"], assertions),
    }


def collect(project: str, port: int) -> dict[str, Any]:
    demo = Demo(project, port)
    gateway = container(project, "gateway")
    mapping = subprocess.check_output(
        ["docker", "port", gateway, "8088/tcp"], text=True, timeout=10
    )
    check(mapping.strip() == f"127.0.0.1:{port}", "Port and project differ")
    workspace = demo.call("A", "workspace")
    check(workspace["scope"] == "FULL" and workspace["revision"], "Expected published FULL")
    baseline = fixture_hash()
    targets = target_hash()
    extraction, crops = recognize()
    requests = {k: build(k) for k in CASES + UNKNOWN}
    requests[TOPIC] = change_topic()
    reports = {}
    for case, request in requests.items():
        ticket = demo.call("A", "reviews", 202, body=request, key=uuid4().hex)
        uid = str(UUID(ticket["review_id"]))
        report = demo.poll("A", "reviews/" + uid, "DONE")
        check(report["review_id"] == uid and report["head_sha"] == request["head_sha"], "Target")
        check(report["scope"] == "FULL" and report["revision"] == workspace["revision"], "Scope")
        reports[case] = report
    program = Path(__file__).with_name("replay.py").read_text(encoding="utf-8")
    replay = probe(project, "review-worker", program, list(requests.values()))
    check(replay["revision"] == workspace["revision"], "Stale proof")
    approved = {r["assertion_id"]: r for r in replay["facts"]}
    check(all(f["revision"] == 1 for f in approved.values()), "Expected initial Quiz dataset")
    ids = [r["review_id"] for r in reports.values()]
    check(len(set(ids)) == len(reports), "Duplicate reports")
    links = {
        (r, handle): (aid, chunk)
        for r, handle, aid, chunk in probe(project, "api", _REFERENCES, ids)
    }
    gold = labels()
    rows = {
        key: observation(demo, gold[key]["file"], reports[key], decision, approved, links, crops)
        for key, decision in zip(requests, replay["decisions"], strict=True)
    }
    check(baseline == fixture_hash() and workspace == demo.call("A", "workspace"), "Data changed")
    return {
        "fixtures_sha256": baseline,
        "targets_sha256": targets,
        "extraction": extraction,
        "cases": rows,
        "controls": controls(),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    run = commands.add_parser("run")
    run.add_argument("--project", required=True)
    run.add_argument("--port", type=int, required=True)
    run.add_argument("--output", type=Path, required=True)
    commands.add_parser("score").add_argument("path", type=Path)
    args = parser.parse_args()
    if args.action == "run":
        check(not args.output.exists(), "Use a fresh output file for every run")
        raw = collect(args.project, args.port)
        metrics = score(raw)
        args.output.parent.mkdir(exist_ok=True, parents=True)
        with args.output.open("x", encoding="utf-8") as file:
            json.dump({"raw": raw, "metrics": metrics}, file, indent=2, allow_nan=False)
            file.write("\n")
    else:
        saved = json.loads(args.path.read_text(encoding="utf-8"))
        metrics = score(saved["raw"])
        check(metrics == saved["metrics"], "Stored metrics differ")
    print(json.dumps(metrics, indent=2))
    return int(bool(metrics["failures"]))


if __name__ == "__main__":
    raise SystemExit(main())
