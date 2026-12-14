"""Measure one import from the first fixture to the first ACTIVE publication."""

import argparse
import json
import time
from pathlib import Path
from typing import Any

from tests.api.check_api import FILES, Demo, check
from tests.observability.check_observability import Operator, docker

_COUNTS = """
import json
from archguard.ingest.database import connect
with connect('agent') as db:
    rows = db.execute('''SELECT scope, count(DISTINCT document_id), count(DISTINCT chunk_id),
        count(DISTINCT assertion_id) FROM active_evidence
        WHERE project_id='quiz' GROUP BY scope ORDER BY scope''').fetchall()
    print(json.dumps({s: dict(documents=d, chunks=c, assertions=a) for s,d,c,a in rows}))
"""


def index_counts(operator: Operator) -> dict[str, Any]:
    raw = docker("exec", operator.ids["review-worker"], "python", "-c", _COUNTS)
    return dict(json.loads(raw))


def publish(demo: Demo) -> dict[str, Any]:
    check(demo.workspaces()[0]["active_snapshot_id"] is None, "Use a fresh Quiz project")
    start = time.monotonic_ns()
    durations: list[int] = []
    drafts = []
    for name in FILES:
        before = time.monotonic_ns()
        drafts.append(demo.upload(name))
        durations.append((time.monotonic_ns() - before) // 1000)
    approved = [c["id"] for draft in drafts for c in draft["candidates"]]
    check(len(approved) == 10, "Unexpected fixture extraction")
    body = {
        "project_id": "quiz",
        "previous_id": None,
        "ruleset": demo.workspaces()[0]["draft"]["version"],
        "imports": [d["import_id"] for d in drafts],
        "approved": approved,
    }
    before = time.monotonic_ns()
    ticket = demo.call("A", "snapshots", 202, body=body)
    demo.poll("A", "snapshots/" + ticket["snapshot_id"], "ACTIVE")
    end = time.monotonic_ns()
    return {
        "uploads_with_checks_us": durations,
        "publication_us": (end - before) // 1000,
        "elapsed_us": (end - start) // 1000,
        "approved": len(approved),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--monitor-port", type=int, default=16686)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    check(args.project != "archguard", "Use a separate test project")
    op = Operator(args.project, args.port, args.monitor_port)
    check(not index_counts(op), "Expected empty index")
    args.output.parent.mkdir(exist_ok=True, parents=True)
    with args.output.open("x", encoding="utf-8") as file:
        data = publish(op.demo)
        data["index"] = index_counts(op)
        check(data["index"]["FULL"]["assertions"] == data["approved"], "Incomplete index")
        json.dump(data, file, indent=2)
        file.write("\n")
    print("Fixture publication (s):", data["elapsed_us"] / 1e6)


if __name__ == "__main__":
    main()
