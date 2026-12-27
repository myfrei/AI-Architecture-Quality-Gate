"""Exercise retirement and recovery in a new synthetic namespace on a disposable API stack."""

import argparse
import base64
import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from uuid import uuid4

from examples.quiz.export import export
from infra import ingest, projects
from tests.api.check_api import check
from tests.api.check_lifecycle import container

from archguard.ingest.config import ROUTE_SOURCES
from archguard.projects.package import EXTRACTORS, load


def batches(stack: str, pid: str, root: Path) -> tuple[str, str]:
    export(root)
    config, requests = root / "project.json", root / "requests.json"
    cfg = json.loads(config.read_text())
    cfg["project_id"] = pid
    config.write_text(json.dumps(cfg, ensure_ascii=False))
    catalog = json.loads(requests.read_text())
    for item in catalog.values():
        item["project_id"] = pid
    requests.write_text(json.dumps(catalog, ensure_ascii=False))
    project, docs = load(root)
    projects.register(stack, project, docs)
    projects.grant(stack, pid, pid, "curator")
    entries: list[dict[str, Any]] = []
    for key, raw in docs.items():
        extractor = EXTRACTORS[project.sources[key]["extractor"]]
        entries.append(
            dict(
                ingest.decode(extractor, raw),
                key=key,
                revision=1,
                source=base64.b64encode(raw).decode(),
                complete=extractor in ROUTE_SOURCES,
            )
        )

    def batch(revision: int) -> str:
        for entry in entries:
            if entry["key"] == "delivery-flow":
                entry["revision"] = revision
        return str(ingest.job(stack, "register", pid, data=json.dumps(entries).encode())["batch"])

    return batch(1), batch(2)


_FAILURE = """
import sys
from unittest.mock import patch
from archguard.ingest import indexes
from archguard.ingest.publish import publish
remote=indexes._vectors
def fail_write(*args, **kwargs):
    if not args[-1]:
        raise RuntimeError('simulated outage')
    return remote(*args, **kwargs)
try:
    with patch.object(indexes, '_vectors', side_effect=fail_write):
        publish(*sys.argv[1:])
except RuntimeError as exc:
    if str(exc) != 'simulated outage':
        raise
else:
    raise AssertionError('Expected a failed vector write')
"""


def verify(stack: str) -> None:
    check(stack != "archguard", "Choose a disposable test stack")
    worker = container(stack, "publication-worker")
    pid = "gc_" + uuid4().hex
    with TemporaryDirectory() as temp:
        first, second = batches(stack, pid, Path(temp) / "fixture")

    def sweep(action: str = "plan") -> dict[str, Any]:
        return ingest.job(stack, "prune-indexes", pid, "30", action)

    before = ingest.job(stack, "publish", pid, first, "first")
    subprocess.run(
        ["docker", "exec", "-i", worker, "python", "-", pid, second, before["snapshot"]],
        input=_FAILURE,
        text=True,
        timeout=180,
        check=True,
    )
    check(ingest.job(stack, "status", pid) == before, "Failure moved the active pointer")
    after = ingest.job(stack, "publish", pid, second, before["snapshot"])
    check(after["projections"]["TEAM"] == before["projections"]["TEAM"], "TEAM changed")
    check(after["projections"]["FULL"] != before["projections"]["FULL"], "FULL unchanged")
    fresh = sweep()
    check(fresh["retired"] == fresh["abandoned"] == 0, "Grace period ignored")
    # Age only rows in the UUID namespace created by this invocation.
    projects._sql(
        stack,
        f"""
        UPDATE snapshot SET retired_at=now()-interval '31 days'
            WHERE project_id='{pid}' AND status='RETIRED';
        UPDATE index_stage SET started_at=now()-interval '31 days' WHERE project_id='{pid}';
    """,
    )
    plan = sweep()
    check(plan["retired"] == plan["abandoned"] == 1, "Wrong index selection")
    check(sweep(plan["plan_sha256"])["applied"] and sweep() == fresh, "Incomplete cleanup")
    check(ingest.job(stack, "status", pid) == after, "Cleanup changed current snapshot")
    restored = ingest.job(stack, "publish", pid, first, after["snapshot"])
    check(restored["projections"] == before["projections"], "Rebuild lost original IDs")
    check(restored["snapshot"] != before["snapshot"], "Missing publication record")
    print("Storage OK: one failed build and one retired FULL collected, TEAM reused, FULL rebuilt")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--stack", required=True)
    verify(cli.parse_args().stack)
