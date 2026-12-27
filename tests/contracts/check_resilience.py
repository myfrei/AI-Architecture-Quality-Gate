"""Exercise fail-closed handling on a disposable, idle local Quiz deployment."""

from __future__ import annotations

import argparse
import json
import subprocess
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from uuid import uuid4

from tests.api.check_api import Demo, check
from tests.api.check_lifecycle import container


def healthy(uid: str) -> bool:
    raw = subprocess.check_output(
        ["docker", "inspect", "-f", "{{.State.Health.Status}}", uid], timeout=10
    )
    return raw.strip() == b"healthy"


@contextmanager
def outage(uid: str) -> Iterator[None]:
    check(healthy(uid), "Expected healthy dependency")
    try:
        subprocess.run(
            ["docker", "stop", "--time", "30", uid],
            check=True,
            stdout=subprocess.DEVNULL,
            timeout=60,
        )
        yield
    finally:
        subprocess.run(["docker", "start", uid], check=True, stdout=subprocess.DEVNULL, timeout=60)
        deadline = time.monotonic() + 150
        while not healthy(uid):
            if time.monotonic() > deadline:
                raise TimeoutError("Dependency did not recover")
            time.sleep(2)


def scenario(demo: Demo, case: str, expected: str, mode: str) -> dict[str, Any]:
    report = demo.review("A", case, uuid4().hex)
    check(
        report["verdict"] == expected and report["explanation_mode"] == mode, "Unexpected fallback"
    )
    paths = [f["path"] for f in report["findings"] if "path" in f]
    if expected == "BLOCK":
        check(
            report.get("capture_cycle") == "PRESENT" and len(paths) == 1 and len(paths[0]) == 5,
            "Proven path lost",
        )
    else:
        check(not paths and "capture_cycle" not in report, "Unproven path")
    return dict(case=case, verdict=expected, mode=mode, paths=len(paths))


def run(project: str, port: int) -> dict[str, Any]:
    check(project != "archguard", "Run only on a separate test deployment")
    demo = Demo(project, port)
    gateway = container(project, "gateway")
    binding = subprocess.check_output(
        ["docker", "port", gateway, "8088/tcp"], timeout=10, text=True
    )
    check(binding.strip() == f"127.0.0.1:{port}", "Gateway and project differ")
    model = container(project, "llm")
    graph = container(project, "neo4j")
    reader = container(project, "graph-reader")
    snapshot = demo.workspaces()
    result: dict[str, Any] = {"baseline": scenario(demo, "P01", "BLOCK", "MODEL")}
    with outage(model):
        result["without_model"] = scenario(demo, "P01", "BLOCK", "TEMPLATE")
    for name, dependency in (("reader", reader), ("graph", graph)):
        with outage(dependency):
            result["without_" + name] = [
                scenario(demo, case, "REVIEW", "TEMPLATE") for case in ("P01", "P07")
            ]
        if name == "reader":
            result["reader_restored"] = scenario(demo, "P01", "BLOCK", "MODEL")
    result["restored"] = [
        scenario(demo, "P01", "BLOCK", "MODEL"),
        scenario(demo, "P07", "PASS", "TEMPLATE"),
    ]
    check(snapshot == demo.workspaces(), "Workspace changed during test")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--disposable-project",
        required=True,
        help="Idle test project. Temporarily stops its LLM and Neo4j in turn.",
    )
    parser.add_argument("--port", required=True, type=int)
    args = parser.parse_args()
    print(json.dumps(run(args.disposable_project, args.port), indent=2))
