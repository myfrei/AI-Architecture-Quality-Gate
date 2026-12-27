"""Exercise the actual gateway, decoders, databases and workers on a dedicated Quiz stack."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from examples.quiz.request import build  # noqa: E402
from infra.stack import private_path  # noqa: E402

FILES = {
    "adr-cdc.png": ("TEAM", "7d1c913d5afae8f55e9a0f9dc8f07aa68d1aff225341fcc9d0cee04668a3f847"),
    "connector-table.pdf": (
        "FULL",
        "199a2a3201331da316d0149cc5976f52a9106d69bd49b1a548012b222b21c089",
    ),
    "delivery-flow.png": (
        "FULL",
        "9836f9c87966b0ded17f70db323f6ae400eb16640bf97144e52cde90e16051b0",
    ),
    "ownership.pdf": ("TEAM", "2f4812b2917e906e98685b97298f506574bd723cf87a946f317a4e250d25d1d6"),
    "sockets.png": ("FULL", "0f9422b16c3ab340ec36881cc0170760897a049e36b238254825d0950240826f"),
}


def check(ok: object, label: str) -> None:
    if not ok:
        raise AssertionError(label)


class Demo:
    def __init__(self, project: str, port: int, project_id: str = "quiz") -> None:
        check(re.fullmatch("[a-z][a-z0-9_-]{0,62}", project_id), "Invalid project ID")
        self.project_id = project_id
        check(re.fullmatch("[a-z0-9][a-z0-9_-]{0,47}", project), "Invalid project")
        self.port = port
        self.root = Path(
            os.environ.get("ARCHGUARD_SECRETS_DIR", Path.home() / ".config" / "archguard" / project)
        )

    def call(
        self,
        alias: str,
        path: str,
        status: int | tuple[int, ...] = 200,
        *,
        body: Any = None,
        key: str = "",
        media: str = "application/json",
        trace_ids: list[str] | None = None,
        timeout: float = 125,
    ) -> Any:
        headers = {}
        if alias:
            check(alias in {"A", "B"}, "Unknown demo identity")
            header = self.root / f"api_{alias}.header"
            private_path(header, 0o600)
            value = header.read_text().strip().partition(": ")[2]
            headers["Authorization"] = value
        if key:
            headers["Idempotency-Key"] = key
        if body is not None:
            headers["Content-Type"] = media
            if not isinstance(body, bytes):
                body = json.dumps(body).encode()
        conn = HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        try:
            conn.request(
                "GET" if body is None else "POST",
                f"/v2/projects/{self.project_id}/" + path,
                body,
                headers,
            )
            reply = conn.getresponse()
            raw = reply.read()
            if trace_ids is not None:
                trace_ids.append(UUID(reply.getheader("X-Request-ID", "")).hex)
            kind = reply.getheader("Content-Type", "")
            check(
                reply.status in ((status,) if isinstance(status, int) else status),
                f"{alias or 'anonymous'} {path.split('/')[0]} HTTP {reply.status}, expected {status}",
            )
            check("no-store" in reply.getheader("Cache-Control", ""), "Response permits caching")
            if kind.startswith("text/event-stream"):
                check(len(raw) <= 2048 and path.endswith("/events"), "Unexpected stream")
                frames = raw.decode("ascii").split("\n\n")
                check(
                    frames[:1] == [": connected"]
                    and frames[-2:] == ["event: end\ndata: recheck", ""],
                    "SSE framing",
                )
                stages = []
                for frame in frames[1:-2]:
                    match = re.fullmatch(
                        r"event: stage\ndata: (authorize|retrieve|graph|decide|explain|guard)",
                        frame,
                    )
                    if not match:
                        raise AssertionError("Non-stage data in SSE")
                    stages.append(match[1])
                return stages
            if kind == "image/png":
                check(raw.startswith(b"\x89PNG\r\n\x1a\n"), "Invalid crop")
                return raw
            data = json.loads(raw)
            if reply.status >= 400:
                check(set(data) == {"code", "request_id"}, "Unsafe error body")
                UUID(data["request_id"])
                if reply.status == 404:
                    check(data["code"] == "NOT_FOUND", "Unequal resource denials")
            return data
        finally:
            conn.close()

    def workspaces(self) -> tuple[dict[str, Any], dict[str, Any]]:
        full = self.call("A", "workspace")
        team = self.call("B", "workspace")
        keys = {
            "display_name",
            "base_sha",
            "sources",
            "project_id",
            "scope",
            "capabilities",
            "access_tag",
            "revision",
        }
        check(
            set(team) == keys and set(full) == keys | {"active_snapshot_id", "draft"},
            "Workspace fields",
        )
        check(full["project_id"] == team["project_id"] == "quiz", "Wrong workspace")
        check(full["scope"] == "FULL" and team["scope"] == "TEAM", "Wrong workspace scope")
        check(set(full["capabilities"]) == {"review", "import", "publish"}, "Curator actions")
        check(team["capabilities"] == ["review"], "Developer actions")
        check(full["access_tag"] != team["access_tag"], "Workspace identity shared")
        for item in (full, team):
            check(re.fullmatch("[0-9a-f]{64}", item["access_tag"]), "Invalid access tag")
            check((item["revision"] is None) == (full["active_snapshot_id"] is None), "Readiness")
        return full, team

    def submit_file(
        self, filename: str, raw: bytes, revision: int, status: int | tuple[int, ...]
    ) -> dict[str, Any]:
        boundary = uuid4().hex
        fields = {
            "doc_key": Path(filename).stem,
            "scope_id": FILES[filename][0],
            "project_id": "quiz",
            "revision": str(revision),
        }
        body = b"".join(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
            for name, value in fields.items()
        )
        body += f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\nContent-Type: application/octet-stream\r\n\r\n'.encode()
        body += raw + f"\r\n--{boundary}--\r\n".encode()
        result = self.call(
            "A", "imports", status, body=body, media=f"multipart/form-data; boundary={boundary}"
        )
        return dict(result)

    def upload(self, filename: str, revision: int = 1) -> dict[str, Any]:
        raw = (ROOT / "examples/quiz/sources" / filename).read_bytes()
        expected = FILES[filename][1]
        check(hashlib.sha256(raw).hexdigest() == expected, "Refusing to approve a changed fixture")
        result = self.submit_file(filename, raw, revision, 202)
        check(result["status"] == "PENDING", f"Recognition failed for {filename}")
        path = "imports/" + result["import_id"]
        check(self.call("A", path) == result, "Draft changed")
        self.call("B", path, 404)
        for candidate in result["candidates"]:
            ref = candidate["source"]
            check(ref["document"] == Path(filename).stem, "Wrong citation")
            self.call("A", "evidence/" + ref["id"])
            self.call("B", "evidence/" + ref["id"], 404)
        return dict(result)

    def poll(self, alias: str, path: str, terminal: str) -> dict[str, Any]:
        for _ in range(120):
            result = self.call(alias, path)
            if result["status"] == terminal:
                return dict(result)
            check(
                result["status"] in {"BUILDING", "QUEUED", "RUNNING"},
                f"Job status {result['status']}",
            )
            time.sleep(0.5)
        raise TimeoutError("Job did not complete")

    def publish(self, previous: str | None = None, revision: int = 1) -> str:
        before, team_before = self.workspaces()
        drafts = [
            self.upload(name, revision if name == "delivery-flow.png" else 1) for name in FILES
        ]
        candidates = [c for d in drafts for c in d["candidates"]]
        check(len(candidates) == 10, "Unexpected number of facts")
        body: dict[str, Any] = {
            "project_id": "quiz",
            "previous_id": previous,
            "ruleset": before["draft"]["version"],
            "imports": [d["import_id"] for d in drafts],
            "approved": [c["id"] for c in candidates],
        }
        self.call("B", "snapshots", 404, body=body)
        self.call("A", "snapshots", 422, body={**body, "approved": body["approved"][:-1]})
        ticket = self.call("A", "snapshots", 202, body=body)
        snapshot = str(ticket["snapshot_id"])
        self.poll("A", "snapshots/" + snapshot, "ACTIVE")
        after, team_after = self.workspaces()
        check(after["active_snapshot_id"] == snapshot, "Active snapshot pointer")
        check(before["access_tag"] == after["access_tag"], "Publication changed curator access")
        check(
            team_before["access_tag"] == team_after["access_tag"], "Publication changed TEAM access"
        )
        if previous is not None:
            check(team_before == team_after, "Closed revision leaked through workspace")
        self.call("B", "snapshots/" + snapshot, 404)
        check(
            self.call("A", "snapshots", 202, body=body)["snapshot_id"] == snapshot,
            "Duplicate snapshot",
        )
        return snapshot

    def review(self, alias: str, case: str, key: str) -> dict[str, Any]:
        request = build(case)
        ticket = self.call(alias, "reviews", (200, 202), body=request, key=key)
        result = self.poll(alias, "reviews/" + ticket["review_id"], "DONE")
        check(
            self.call(alias, "reviews", 200, body=request, key=key) == result,
            "Idempotency replay changed",
        )
        check(result["head_sha"] == request["head_sha"], "Wrong target")
        return result

    def checks(self) -> None:
        self.call("", "workspace", 401)
        self.call("", "examples", 401)
        workspace_a, workspace_b = self.workspaces()
        cases = json.loads((ROOT / "examples/quiz/cases.json").read_text())
        catalog = {"examples": [{"id": c["id"], "request": build(c["id"])} for c in cases]}
        for alias in ("A", "B"):
            entries = self.call(alias, "examples")["examples"]
            check(
                {"examples": [{"id": e["id"], "request": e["request"]} for e in entries]}
                == catalog,
                "Example differs from a public request",
            )
        self.call("", "reviews/" + str(uuid4()), 401)
        self.call("B", "reviews/" + str(uuid4()), 404)
        self.call("B", "evidence/" + str(uuid4()), 404)
        key = uuid4().hex
        request = build("P01")
        self.call("B", "reviews", 404, body={**request, "project_id": "unavailable"}, key=key)
        self.call("B", "reviews", 422, body={**request, "scope": "FULL"}, key=key)
        self.call("B", "reviews", 422, body=request)
        self.call("B", "reviews", 422, body=b'{"project_id":"quiz","project_id":"quiz"}', key=key)
        self.call("B", "reviews", 413, body=b"x" * (512 * 1024 + 1), key=key)
        self.call("A", "imports", 422, body=b"invalid", media="multipart/form-data")
        self.call("A", "snapshots", 422, body={"project_id": "quiz", "approved": []})
        self.call("B", "imports", 404, body={})
        with ThreadPoolExecutor(max_workers=4) as pool:
            tickets = list(
                pool.map(
                    lambda _: self.call("A", "reviews", (200, 202), body=request, key=key), range(4)
                )
            )
        check(
            len({ticket["review_id"] for ticket in tickets}) == 1, "Duplicate concurrent submission"
        )
        full = self.review("A", "P01", key)
        team = self.review("B", "P01", key)
        check(full["revision"] == workspace_a["revision"], "Unexpected FULL revision")
        check(team["revision"] == workspace_b["revision"], "Unexpected TEAM revision")
        check(full == self.review("A", "P01", key), "Full result changed")
        check(full["verdict"] == team["verdict"] == "BLOCK", "Wrong CDC verdict")
        check(
            full["capture_cycle"] == "PRESENT" and len(full["findings"][0]["path"]) == 5,
            "Missing path",
        )
        check(full["review_id"] != team["review_id"], "Idempotency shared across identities")
        for marker in (
            "connector-table",
            "delivery-flow",
            "worker",
            "capture_cycle",
            "path",
            "WS-01",
            full["revision"],
        ):
            check(marker not in json.dumps(team), "Private data in TEAM")
        self.call("A", "reviews", 409, body=build("P02"), key=key)
        for alias, other, report in (("A", "B", full), ("B", "A", team)):
            self.call(other, "reviews/" + report["review_id"], 404)
            path = "reviews/" + report["review_id"] + "/events"
            self.call("", path, 401)
            self.call(other, path, 404)
            stages = self.call(alias, path)
            check(
                stages[:2] == ["authorize", "retrieve"] and stages[-1:] == ["guard"],
                "Stage history",
            )
            for ref in report["findings"][0]["sources"]:
                self.call(alias, "evidence/" + ref["id"])
                self.call(other, "evidence/" + ref["id"], 404)
        check(self.review("B", "P09", uuid4().hex)["verdict"] == "REVIEW", "Hidden rule disclosed")
        for case in cases:
            result = self.review("A", case["id"], uuid4().hex)
            check(
                result["verdict"] == case["verdict"]
                and result.get("capture_cycle") == case["cycle"],
                "Incorrect result for " + case["id"],
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument(
        "--publish-demo",
        action="store_true",
        help="Approve only the bundled fixtures on an empty test project",
    )
    args = parser.parse_args()
    demo = Demo(args.project, args.port)
    if args.publish_demo:
        demo.publish()
        print("Five imports, ten crops and snapshot publication: OK", flush=True)
    demo.checks()
    print("A/B/A, owner isolation, retries and 15 reviews: OK")
