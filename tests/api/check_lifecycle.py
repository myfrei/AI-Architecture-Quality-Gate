"""Exercise permission changes and worker recovery on an isolated Quiz demo only."""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from examples.quiz.request import build  # noqa: E402
from infra import access  # noqa: E402
from tests.api.check_api import Demo, check  # noqa: E402


def container(project: str, service: str) -> str:
    ids = subprocess.check_output(
        [
            "docker",
            "ps",
            "-q",
            "--filter",
            f"label=com.docker.compose.project={project}",
            "--filter",
            f"label=com.docker.compose.service={service}",
        ],
        text=True,
        timeout=15,
    ).splitlines()
    check(len(ids) == 1, f"Expected a single {service}")
    return ids[0]


def verify(project: str, port: int, revision: int) -> None:
    demo = Demo(project, port)
    check(project != "archguard" and revision > 1, "Use a dedicated demo and a new revision")
    gateway = container(project, "gateway")
    mapping = subprocess.check_output(
        ["docker", "port", gateway, "8088/tcp"], text=True, timeout=15
    )
    check(mapping.strip() == f"127.0.0.1:{port}", "Port and project differ")
    worker = container(project, "review-worker")
    api = container(project, "api")

    def state(uid: str) -> str:
        # Use the API's read privileges to check the fenced write, even after role revocation.
        code = """
import sys
from archguard.ingest.database import connect
with connect('api') as db:
    print(*db.execute('''SELECT status,attempt,count(o.review_id) FROM review r
        LEFT JOIN review_output o ON o.review_id=r.id
        WHERE r.id=%s GROUP BY status,attempt''', (sys.argv[1],)).fetchone())
"""
        return subprocess.check_output(
            ["docker", "exec", api, "python", "-c", code, str(UUID(uid))], text=True, timeout=10
        ).strip()

    def restart() -> None:
        subprocess.run(
            ["docker", "restart", "--time", "1", worker],
            check=True,
            stdout=subprocess.DEVNULL,
            timeout=20,
        )

    def running() -> str:
        restart()  # cold model initialization provides time to observe the running job
        job = demo.call("A", "reviews", 202, body=build("P01"), key=uuid4().hex)
        uid = str(job["review_id"])
        for _ in range(250):
            status = demo.call("A", "reviews/" + uid)["status"]
            if status == "RUNNING":
                return uid
            check(status == "QUEUED", "Job already finished")
            time.sleep(0.03)
        raise TimeoutError("Worker never claimed the job")

    def crop(report: dict[str, Any]) -> str:
        return "evidence/" + str(report["findings"][0]["sources"][0]["id"])

    previous = demo.workspaces()[0]["active_snapshot_id"]
    check(previous, "Publish the bundled demo first")
    a = demo.review("A", "P01", uuid4().hex)
    b = demo.review("B", "P01", uuid4().hex)
    image = demo.call("B", crop(b))
    check(previous != demo.publish(previous, revision), "Revision must be new")
    check(demo.call("B", "reviews/" + b["review_id"]) == b, "TEAM report changed")
    check(demo.call("B", crop(b)) == image, "TEAM crop changed")
    demo.call("A", "reviews/" + a["review_id"], 409)
    demo.call("A", crop(a), 404)
    print("FULL revision changed, TEAM stable: OK", flush=True)

    a = demo.review("A", "P01", uuid4().hex)
    before_a, before_b = demo.workspaces()
    job = running()
    try:
        access.execute(project, "suspend", "A", project_id="quiz")
        demo.call("A", "workspace", 404)
        demo.call("A", "examples", 404)
        demo.call("A", "reviews/" + job, 404)
        demo.call("A", "reviews/" + a["review_id"], 404)
        demo.call("A", crop(a), 404)
        check(demo.call("B", "reviews/" + b["review_id"]) == b, "TEAM rights affected")
        for _ in range(30):
            if state(job) == "STALE 1 0":
                break
            time.sleep(0.5)
        else:
            raise TimeoutError("Expected a stale job without a saved report")
    finally:
        access.execute(project, "restore", "A", project_id="quiz")
    after_a, after_b = demo.workspaces()
    check(before_a["access_tag"] != after_a["access_tag"], "Regrant reused the access tag")
    check(before_b == after_b, "Curator regrant changed the developer workspace")
    demo.call("A", "reviews/" + a["review_id"], 404)
    demo.call("A", crop(a), 404)
    print("Revocation in flight and after regrant: OK", flush=True)

    job = running()
    restart()
    result = demo.poll("A", "reviews/" + job, "DONE")
    check(result["verdict"] == "BLOCK" and state(job) == "DONE 2 1", "Unexpected retry result")
    print("Expired lease, two attempts, one result: OK")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--revision", type=int, required=True, help="New delivery-flow revision")
    args = parser.parse_args()
    verify(args.project, args.port, args.revision)
