"""Run only on a dedicated, local multiproject test installation with synthetic inputs."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from uuid import uuid4

from infra import access, projects
from tests.api.check_api import Demo, check
from tests.api.check_lifecycle import container

from archguard.projects.package import Project, load

ROOT = Path(__file__).resolve().parents[2]
VERSIONS = {
    "orders": "6d7cd490a426541317b2d2fe2ad5830e6df8ef79c0a8bc2a3605ad601e7041d6",
    "warehouse": "6af59290052e0d390e2cfb604bc1c21f3042587cfa3890f9673fdb183a6c8196",
}
SQL = "apps/checkout/sql/change.sql"
ROUTE = "components/picking/ws/inbound.json"
UPDATE = "UPDATE billing.invoice SET quantity = 2"
Row = dict[str, Any]


def docker(*args: str) -> str:
    return subprocess.check_output(["docker", *args], text=True, timeout=25).strip()


def inventory(stack: str) -> Row:
    ids = docker("ps", "-q", "--filter", "label=com.docker.compose.project=" + stack).split()
    check(ids, "No active services")
    template = '{{index .Config.Labels "com.docker.compose.service"}} {{.Image}} {{.Id}} {{.State.StartedAt}}'
    observed = {}
    for line in docker("inspect", "--format", template, *ids).splitlines():
        name, image, uid, started = line.split()
        observed[name] = dict(image=image, container=uid, started=started)
    return dict(sorted(observed.items()))


def check_package(path: Path, expected: str) -> Project:
    p = load(path)[0]
    check(
        p.project_id == expected and p.version == VERSIONS[expected], "Refusing changed test data"
    )
    return p


def stage(api: Demo, package: Project, reviewer: str) -> None:
    current = api.call(reviewer, "workspace")
    draft = current["draft"]
    check(draft["version"] == package.version, "Unexpected pending version")
    imports = []
    approved = []
    for source in draft["sources"]:
        body = dict(
            project_id=package.project_id,
            doc_key=source["id"],
            revision=source["revision"],
            version=package.version,
        )
        incoming = api.call(reviewer, "imports", 202, body=body)
        check(
            incoming["status"] == "PENDING" and not incoming.get("warnings"),
            "Unverified extraction",
        )
        imports.append(incoming["import_id"])
        for c in incoming["candidates"]:
            api.call(reviewer, "evidence/" + c["source"]["id"])
            approved.append(c["id"])
    check(len(approved) == {"orders": 2, "warehouse": 3}[package.project_id], "Check fixture facts")
    ticket = api.call(
        reviewer,
        "snapshots",
        202,
        body=dict(
            project_id=package.project_id,
            ruleset=package.version,
            previous_id=current["active_snapshot_id"],
            imports=imports,
            approved=approved,
        ),
    )
    api.poll(reviewer, "snapshots/" + ticket["snapshot_id"], "ACTIVE")


def register(stack: str, folder: Path) -> None:
    subprocess.run(
        [
            sys.executable,
            str(ROOT / "infra/projects.py"),
            "register",
            str(folder),
            "--stack",
            stack,
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        timeout=120,
    )


def submit(api: Demo, who: str, package: Project, key: str, path: str = SQL) -> str:
    proposed = UPDATE if path == SQL else '{"websocket":["/dispatch"]}'
    body = projects.request(package, path, proposed, "Проверить изменение")
    reply = api.call(who, "reviews", 202, body=body, key=key)
    return "reviews/" + str(reply["review_id"])


def result(api: Demo, who: str, path: str, verdict: str) -> Row:
    report = api.poll(who, path, "DONE")
    check(report["verdict"] == verdict, "Unexpected verdict for " + api.project_id)
    return report


def orders(stack: str, port: int, folder: Path) -> None:
    p = check_package(folder, "orders")
    register(stack, folder)
    register(stack, folder)
    for who, role in (("A", "developer"), ("B", "curator")):
        projects.grant(stack, "orders", who, role)
        access.execute(stack, "issue", who)
    api = Demo(stack, port, "orders")
    check(api.call("A", "workspace")["base_sha"] is None, "Use a new installation")
    check(api.call("A", "examples") == {"examples": []}, "Unexpected default examples")
    api.call(
        "A",
        "reviews",
        503,
        body=projects.request(p, SQL, UPDATE, "Проверить изменение"),
        key=uuid4().hex,
    )
    stage(api, p, "B")
    result(api, "A", submit(api, "A", p, uuid4().hex), "BLOCK")


def predicate(stack: str, port: int, folder: Path) -> None:
    """Promote the two v2 declarations together on the verified Orders fixture."""
    original = check_package(folder, "orders")
    api = Demo(stack, port, "orders")
    initial = api.call("B", "workspace")
    check(initial["draft"]["version"] == original.version, "Expected the original Orders draft")
    check(initial["active_snapshot_id"], "Publish Orders first")
    foreign = UPDATE + " WHERE id = 31"

    def review(project: Project, sql: str, verdict: str) -> Row:
        payload = projects.request(project, SQL, sql, "Проверить изменение")
        ticket = api.call("A", "reviews", 202, body=payload, key=uuid4().hex)
        return result(api, "A", "reviews/" + ticket["review_id"], verdict)

    first = review(original, foreign, "REVIEW")
    with TemporaryDirectory() as tmp:
        folder_v2 = Path(tmp) / "orders"
        shutil.copytree(folder, folder_v2)
        doc = folder_v2 / "project.json"
        config = json.loads(doc.read_text())
        config["files"][0]["parser"] = "sql.update.v2"
        config["rules"][0]["type"] = "ownership.write.v2"
        doc.write_text(json.dumps(config))
        candidate = load(folder_v2)[0]
        register(stack, folder_v2)
    waiting = review(original, foreign, "REVIEW")
    check(first["revision"] == waiting["revision"], "Draft affected a live check")
    stage(api, candidate, "B")
    block = review(candidate, foreign, "BLOCK")
    check(block["revision"] != first["revision"], "No new visible edition")
    check(block["head_sha"] == first["head_sha"], "The patch changed between editions")
    finding = block["findings"][0]
    check(finding["rule"] == "DB-01", "Expected an ownership decision")
    proof = finding["sources"][0]
    check(proof["document"] == "owners" and proof["page"] == 1, "Missing ownership row")
    api.call("A", "evidence/" + proof["id"])
    review(candidate, "UPDATE checkout.orders SET quantity = 2 WHERE id = 31", "PASS")
    review(candidate, foreign + " AND quantity = 1", "REVIEW")
    review(candidate, "UPDATE unknown.invoice SET quantity = 2 WHERE id = 31", "REVIEW")


def collision(stack: str, port: int, folder: Path) -> None:
    p = check_package(folder, "warehouse")
    first = check_package(ROOT / "examples/orders", "orders")
    register(stack, folder)
    api, other = Demo(stack, port, "warehouse"), Demo(stack, port, "orders")
    for who, role in (("A", "curator"), ("B", "developer")):
        projects.grant(stack, "warehouse", who, role)
    if api.call("A", "workspace")["active_snapshot_id"] is None:
        stage(api, p, "A")
    team = api.call("B", "workspace")
    check([s["id"] for s in team["sources"]] == ["owners"] and "draft" not in team, "Hidden source")
    check(
        other.call("A", "workspace")["scope"] == "TEAM"
        and api.call("A", "workspace")["scope"] == "FULL",
        "Project roles",
    )
    api.call("B", "imports", 404, body={})
    key = uuid4().hex
    left = submit(api, "A", p, key)
    right = submit(other, "A", first, key)
    check(left != right, "Ticket collision")
    result(api, "A", left, "PASS")
    block = result(other, "A", right, "BLOCK")
    cited = block["findings"][0]["sources"][0]
    check(cited["document"] == "owners", "Source key")
    other.call("A", "evidence/" + cited["id"])
    api.call("A", "evidence/" + cited["id"], 404)
    api.call("A", right, 404)
    other.call("A", left, 404)
    api.call(
        "A", "reviews", 404, body=projects.request(first, SQL, UPDATE, "Проверить"), key=uuid4().hex
    )
    full = result(api, "A", submit(api, "A", p, uuid4().hex, ROUTE), "BLOCK")
    ref = full["findings"][0]["sources"][0]
    check(ref["document"] == "entry", "Wrong policy")
    api.call("B", "evidence/" + ref["id"], 404)
    hidden = result(api, "B", submit(api, "B", p, uuid4().hex, ROUTE), "REVIEW")
    check(
        "entry" not in json.dumps(hidden) and "WS-01" not in json.dumps(hidden),
        "Hidden source in report",
    )


def update(stack: str, port: int, folder: Path) -> None:
    """Hold only the idle test worker until the publisher switches the FULL policy."""
    p = check_package(folder, "warehouse")
    api = Demo(stack, port, "warehouse")
    prior = api.call("B", "workspace")
    independent = Demo(stack, port, "orders")
    first = check_package(ROOT / "examples/orders", "orders")
    with TemporaryDirectory() as tmp:
        new = Path(tmp) / "candidate"
        shutil.copytree(folder, new)
        data = json.loads((new / "project.json").read_text())
        data["sources"][1]["title"] = "Подключение терминалов склада"
        (new / "project.json").write_text(json.dumps(data))
        candidate = load(new)[0]
        register(stack, new)
    worker = container(stack, "review-worker")
    docker("pause", worker)
    try:
        stale = submit(api, "A", p, uuid4().hex, ROUTE)
        stable = submit(api, "B", p, uuid4().hex)
        unaffected = submit(independent, "A", first, uuid4().hex)
        stage(api, candidate, "A")
    finally:
        docker("unpause", worker)
    check(prior == api.call("B", "workspace"), "TEAM changed")
    api.call("A", stale, 409)
    result(api, "B", stable, "PASS")
    result(independent, "A", unaffected, "BLOCK")
    check(
        docker(
            "exec",
            container(stack, "api"),
            "python",
            "-c",
            "from archguard.ingest.database import connect; import sys\nwith connect('api') as db:\n print(*db.execute('SELECT status, count(o.review_id) FROM review r LEFT JOIN review_output o ON o.review_id=r.id WHERE r.id=%s GROUP BY status',(sys.argv[1],)).fetchone())",
            stale.split("/")[1],
        )
        == "STALE 0",
        "Stale report persisted",
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stack", required=True)
    parser.add_argument("--port", required=True, type=int)
    parser.add_argument("--package", type=Path)
    parser.add_argument("step", choices=("inventory", "orders", "warehouse", "update", "predicate"))
    args = parser.parse_args()
    check(args.stack != "archguard", "Use a disposable test stack")
    gateway = container(args.stack, "gateway")
    check(docker("port", gateway, "8088/tcp") == f"127.0.0.1:{args.port}", "Wrong gateway")
    before = inventory(args.stack)
    if args.step == "inventory":
        print(json.dumps(before, indent=2))
        return
    if not args.package:
        parser.error("--package is required")
    {"orders": orders, "warehouse": collision, "update": update, "predicate": predicate}[args.step](
        args.stack, args.port, args.package
    )
    check(before == inventory(args.stack), "Deployment changed")
    print("OK", args.step, "unchanged services", len(before))


if __name__ == "__main__":
    main()
