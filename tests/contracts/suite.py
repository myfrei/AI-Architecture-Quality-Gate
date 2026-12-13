"""Run live acceptance checks last, on an idle disposable Quiz deployment."""

from __future__ import annotations

import argparse
import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from tests.agent import check_agent
from tests.api import check_lifecycle
from tests.api.check_api import check
from tests.contracts import check_document, check_resilience
from tests.observability.check_observability import Operator


def collect(project: str, port: int, monitor: int, revision: int) -> dict[str, Any]:
    check(project != "archguard" and revision > 1, "Use a disposable project and a new revision")
    op = Operator(project, port, monitor)
    check("llm" in op.ids and op.demo.workspaces()[0]["revision"], "Expected active Quiz model")
    results: dict[str, Any] = {}

    def record(name: str, action: Callable[[], object]) -> None:
        print(f"Running {name}", flush=True)
        started = time.monotonic()
        value = action()
        results[name] = dict(passed=True, elapsed_ms=round((time.monotonic() - started) * 1000))
        if name == "recovery":
            results[name]["observations"] = value

    record("api", op.demo.checks)
    record("agent", lambda: check_agent.verify(project, port, False))
    record("telemetry", op.run)
    record("document", lambda: check_document.verify(project, port, monitor))
    record("recovery", lambda: check_resilience.run(project, port))
    record("lifecycle", lambda: check_lifecycle.verify(project, port, revision))
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--disposable-project",
        required=True,
        help="Stops and restores dependencies, changes revision and demo rights",
    )
    parser.add_argument("--port", required=True, type=int)
    parser.add_argument("--monitor-port", type=int, default=16686)
    parser.add_argument("--revision", type=int, required=True)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    check(not args.output.exists(), "Use a new report path")
    args.output.parent.mkdir(exist_ok=True, parents=True)
    observations = collect(args.disposable_project, args.port, args.monitor_port, args.revision)
    with args.output.open("x", encoding="utf-8") as file:
        json.dump(observations, file, indent=2)
        file.write("\n")
