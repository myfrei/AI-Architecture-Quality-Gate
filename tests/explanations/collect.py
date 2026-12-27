"""Record one sequential HTTP block on an isolated, already published demo stack."""

import argparse
import hashlib
import json
import subprocess
import time
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from infra.generation import PROFILES
from tests.api.check_api import Demo, check
from tests.explanations.cases import BLOCKS, ROOT, cases, sequence
from tests.projects.acceptance import docker, inventory

_QUERY = """
import json, sys
from archguard.ingest.database import connect
with connect("api") as db:
    rows = db.execute(
        "SELECT review_id::text, state, tool FROM step WHERE review_id=ANY(%s::uuid[]) "
        "ORDER BY ordinal", (sys.argv[1:],)
    ).fetchall()
    print(json.dumps(rows))
"""


def measure(client: Demo, body: dict[str, str], scope: str) -> tuple[str, dict[str, Any]]:
    full = "A" if client.project_id == "quiz" else "B"
    actor = full if scope == "FULL" else ("B" if full == "A" else "A")
    workspace = client.call(actor, "workspace")
    check(workspace["scope"] == scope, "Unexpected membership")
    key = uuid4().hex
    start = time.monotonic_ns()
    job = client.call(actor, "reviews", 202, body=body, key=key)
    uid = str(UUID(job["review_id"]))
    for _ in range(1200):
        result = client.call(actor, "reviews/" + uid)
        if result["status"] == "DONE":
            break
        check(result["status"] in {"QUEUED", "RUNNING"}, "Unfinished review")
        time.sleep(0.1)
    else:
        raise TimeoutError
    elapsed = (time.monotonic_ns() - start) // 1000
    check(result.pop("review_id") == uid, "Wrong review")
    check(result["head_sha"] == body["head_sha"] and result["scope"] == scope, "Wrong input")
    check(result["revision"] == workspace["revision"], "Wrong projection")
    # Download after stopping the timer. Compare actual crops without keeping their URLs.
    for finding in result["findings"]:
        for source in finding["sources"]:
            data = client.call(actor, "evidence/" + str(UUID(source.pop("id"))))
            source["png_sha256"] = hashlib.sha256(data).hexdigest()
    return uid, dict(elapsed_us=elapsed, report=result)


def run(stack: str, port: int, block: str) -> dict[str, Any]:
    check(stack != "archguard", "Use a dedicated demo deployment")
    items = inventory(stack)
    gateway = items["gateway"]["container"]
    check(docker("port", gateway, "8088/tcp") == f"127.0.0.1:{port}", "Wrong stack")
    enabled = block.startswith("gguf")
    check(("llm" in items) == enabled, "Unexpected serving profile")
    dirty = subprocess.check_output(
        ["git", "status", "--porcelain", "--", "backend", "infra", "examples"], cwd=ROOT
    )
    check(not dirty, "Runtime or fixtures have local edits")
    meta = {
        "context": "verified-target-v2",
        "runtime": subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
        ).strip(),
        "images": {key: item["image"] for key, item in items.items()},
        "docker": json.loads(
            docker(
                "info",
                "--format",
                '{"arch":"{{.Architecture}}","cpus":{{.NCPU}},"bytes":{{.MemTotal}}}',
            )
        ),
    }
    if enabled:
        serving = PROFILES["gguf"]
        check(serving.image.endswith("@" + items["llm"]["image"]), "Unexpected model image")
        serving.verify()
        meta["model"] = {"name": serving.model, "revision": serving.revision}
    inputs = cases()
    clients = {p: Demo(stack, port, p) for p in ("quiz", "orders")}
    for key in ("P01", "P05", "O01"):
        measure(clients[inputs[key]["project_id"]], inputs[key], "FULL")
    rows = {}
    for key, scope in sequence(block):
        body = inputs[key]
        uid, row = measure(clients[body["project_id"]], body, scope)
        rows[uid] = dict(case=key, **row, steps=[])
        print(block, key, scope, row["report"]["explanation_mode"], flush=True)
    for uid, state, tool in json.loads(
        docker("exec", items["api"]["container"], "python", "-c", _QUERY, *rows)
    ):
        if state in {"explain", "guard"}:
            rows[uid]["steps"].append([state, tool])
    check(inventory(stack) == items, "Service restarted during block")
    return dict(block=block, environment=meta, rows=list(rows.values()))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("block", choices=BLOCKS)
    cli.add_argument("--stack", required=True)
    cli.add_argument("--port", type=int, required=True)
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args()
    output = args.out / (args.block + ".json")
    check(args.out.is_dir() and not output.exists(), "Use a new output path")
    data = run(args.stack, args.port, args.block)
    with output.open("x", encoding="utf-8") as target:
        json.dump(data, target, ensure_ascii=False, separators=(",", ":"))
        target.write("\n")
