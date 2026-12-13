"""Local Compose lifecycle. Runtime operations never fetch images."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import stat
import subprocess
import sys
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from typing import Any

INFRA = Path(__file__).resolve().parent
API_SERVICES = ("decoder", "api", "review-worker", "publication-worker")
DATABASES = ("postgres", "neo4j", "qdrant")
KEYS = (
    "pg_admin",
    "pg_api",
    "pg_ingest",
    "pg_agent",
    "neo4j_auth",
    "qdrant_admin",
    "qdrant_reader",
)


class StackError(Exception):
    pass


def private_path(path: Path, permissions: int, *, directory: bool = False) -> None:
    meta = path.lstat()
    correct_type = stat.S_ISDIR(meta.st_mode) if directory else stat.S_ISREG(meta.st_mode)
    if (
        not correct_type
        or meta.st_uid != os.getuid()
        or stat.S_IMODE(meta.st_mode) != permissions
        or (not directory and meta.st_nlink != 1)
    ):
        raise StackError(f"Check file type, owner and mode {permissions:o} for {path.name}")


def check_secrets(root: Path) -> None:
    private_path(root, 0o700, directory=True)
    values: set[bytes] = set()
    for name in KEYS:
        path = root / name
        private_path(path, 0o600)
        prefix = b"neo4j/" if name == "neo4j_auth" else b""
        with path.open("rb") as stream:
            raw = stream.read(80)
        if not re.fullmatch(prefix + rb"[a-f0-9]{64}\n", raw):
            raise StackError(f"Invalid credential file: {name}")
        values.add(raw.removeprefix(prefix))
    if len(values) != len(KEYS):
        raise StackError("Credentials must be unique")


def initialize(root: Path) -> None:
    if root.resolve().is_relative_to(INFRA.parent):
        raise StackError("Keep credentials outside the repository")
    if not root.exists():
        root.mkdir(mode=0o700, parents=True)
        for name in KEYS:
            prefix = "neo4j/" if name == "neo4j_auth" else ""
            fd = os.open(root / name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "w", encoding="ascii") as stream:
                stream.write(prefix + secrets.token_hex(32) + "\n")
    check_secrets(root)


def verify_services(
    rows: list[dict[str, Any]],
    project: str,
    port: int,
    *,
    api: bool = False,
    inference: bool = False,
) -> None:
    required = {*DATABASES, "gateway"}
    if api:
        required.update(API_SERVICES)
    if inference:
        required.add("llm")
    if {r["Service"] for r in rows} != required or len(rows) != len(required):
        raise StackError("Expected one healthy container for each service")
    for row in rows:
        service = row["Service"]
        if row["State"] != "running" or row["Health"] != "healthy":
            raise StackError(f"{service} is not healthy")
        network = "control" if service == "gateway" else "data"
        expected_network = "none" if service == "decoder" else f"{project}_{network}"
        expected = {expected_network}
        if service == "llm":
            expected = {f"{project}_inference"}
        elif inference and service == "review-worker":
            expected.add(f"{project}_inference")
        if set(row["Networks"].split(",")) != expected:
            raise StackError(f"Unexpected network for {service}")
        ports = [
            (p["URL"], p["PublishedPort"], p["TargetPort"], p["Protocol"])
            for p in row.get("Publishers") or []
            if p.get("PublishedPort")
        ]
        expected_ports = [("127.0.0.1", port, 8088, "tcp")] if service == "gateway" else []
        if ports != expected_ports:
            raise StackError(f"Unexpected port mapping for {service}")


def probe_gateway(port: int, *, api: bool = False) -> None:
    conn = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request("GET", "/healthz")
        reply = conn.getresponse()
        if reply.status != 200 or json.loads(reply.read(1024)) != {
            "service": "gateway",
            "status": "ok",
        }:
            raise StackError("Unexpected gateway response")
        if api:
            conn.request("GET", "/")
            page = conn.getresponse()
            if (
                page.status != 200
                or page.getheader("Content-Type", "").split(";")[0] != "text/html"
                or "connect-src 'self'" not in page.getheader("Content-Security-Policy", "")
                or b'src="/assets/' not in page.read(8192)
            ):
                raise StackError("Expected the local ArchGuard UI at the gateway")
            conn.request("GET", "/v1/reviews/00000000-0000-0000-0000-000000000000")
            denial = conn.getresponse()
            if (
                denial.status != 401
                or "no-store" not in denial.getheader("Cache-Control", "")
                or json.loads(denial.read(1024)).get("code") != "UNAUTHENTICATED"
            ):
                raise StackError("Expected an authentication challenge from the API")
    finally:
        conn.close()


def execute(
    action: str, project: str, root: Path, port: int, *, api: bool = False, llm: str | None = None
) -> None:
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,47}", project) or not 1 <= port <= 65535:
        raise StackError("Invalid project name or port")
    if not root.is_absolute() or root.resolve().is_relative_to(INFRA.parent):
        raise StackError("Use an absolute secrets directory outside the repository")
    env = dict(os.environ, ARCHGUARD_SECRETS_DIR=str(root), ARCHGUARD_PORT=str(port))
    api = api or llm is not None
    if api or action == "prepare":
        sys.path.insert(0, str(INFRA.parent))
        from infra.ingest import MODEL, RERANKER, prepare

        if llm is not None:
            from infra.generation import PROFILES

            if llm not in PROFILES:
                raise StackError("Unsupported LLM profile")
            serving = PROFILES[llm]
            if action == "prepare":
                serving.prepare()
            elif action in {"up", "check"}:
                serving.verify()
            env.update(serving.environment())

        if action == "prepare":
            prepare()
            for component, context in (
                ("api", INFRA / "api"),
                ("agent", INFRA / "agent"),
                ("gateway", INFRA.parent / "frontend"),
            ):
                options = []
                if component == "api":
                    options = ["--build-context", f"fixtures={INFRA.parent / 'examples'}"]
                subprocess.run(
                    [
                        "docker",
                        "build",
                        "--pull=false",
                        *options,
                        "-t",
                        f"archguard-{component}:local",
                        str(context),
                    ],
                    check=True,
                    timeout=900,
                )
            return
        if action == "up" and not all(
            (root_dir / name).is_file()
            for root_dir in (MODEL, RERANKER)
            for name in ("model.onnx", "tokenizer.json")
        ):
            raise StackError("Run stack.py prepare before starting the API")
        env.update(ARCHGUARD_MODEL_DIR=str(MODEL), ARCHGUARD_RERANK_DIR=str(RERANKER))

    def docker(*args: str, capture: bool = False) -> str:
        result = subprocess.run(
            ["docker", *args],
            env=env,
            cwd=INFRA,
            check=True,
            text=True,
            stdout=subprocess.PIPE if capture else None,
            timeout=900 if action == "pull" or llm == "vllm" else 240,
        )
        return result.stdout or ""

    def compose(*args: str, capture: bool = False) -> str:
        return docker(
            "compose",
            "--project-name",
            project,
            "--file",
            "compose.yaml",
            *(("--file", "api/compose.yaml") if api else ()),
            *(("--file", "agent/compose.yaml", "--file", f"agent/{llm}.yaml") if llm else ()),
            *args,
            capture=capture,
        )

    if action == "init":
        if (
            not root.exists()
            and docker(
                "volume",
                "ls",
                "-q",
                "--filter",
                f"label=com.docker.compose.project={project}",
                capture=True,
            ).strip()
        ):
            raise StackError("Existing volumes detected. Restore the original secrets directory.")
        initialize(root)
        print(f"Credentials ready in {root}")
        return
    if not llm and action in {"up", "stop"}:
        services = compose("ps", "--services", capture=True).splitlines()
        if "llm" in services:
            raise StackError("This project includes local generation. Specify --llm PROFILE.")
        if not api and set(services).intersection(API_SERVICES):
            raise StackError("This project includes API services. Repeat with --api.")
    if action == "stop":
        compose("stop")
        return
    if action == "status":
        compose("ps", "--all")
        return
    if action == "pull":
        compose("--profile", "tools", "pull", "--policy", "missing")
        return

    check_secrets(root)
    if action == "up":
        compose("up", "-d", "--wait", "--wait-timeout", "150", "--pull", "never", *DATABASES)
    expected = hashlib.sha256((root / "neo4j_auth").read_bytes()).hexdigest()
    mounted = compose("exec", "-T", "neo4j", "sha256sum", "/run/auth/neo4j", capture=True)
    if not secrets.compare_digest(expected, mounted.partition(" ")[0]):
        raise StackError("Neo4j credentials differ from the running container")
    mode = "init" if action == "up" else "check"
    job = ("run", "--rm", "-T", "--no-deps", "--pull", "never")
    compose(*job, "sql", mode)
    compose("exec", "-T", "neo4j", "bash", "/opt/schema/run.sh", mode)
    compose(*job, "vectors", mode)
    if action == "up":
        compose(
            "up",
            "-d",
            "--wait",
            "--wait-timeout",
            "600" if llm == "vllm" else "120",
            "--pull",
            "never",
            "gateway",
            *(API_SERVICES if api else ()),
            *(("llm",) if llm else ()),
        )
    status = compose("ps", "--format", "json", capture=True)
    verify_services(
        [json.loads(s) for s in status.splitlines() if s],
        project,
        port,
        api=api,
        inference=bool(llm),
    )
    for network in ("data", "inference") if llm else ("data",):
        if (
            docker(
                "network",
                "inspect",
                f"{project}_{network}",
                "--format",
                "{{.Internal}}",
                capture=True,
            ).strip()
            != "true"
        ):
            raise StackError(f"Network {network} must be internal")
    probe_gateway(port, api=api)
    print(f"ArchGuard: OK  http://127.0.0.1:{port}/healthz")


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the local ArchGuard data services.")
    parser.add_argument(
        "action", choices=("init", "pull", "prepare", "up", "check", "status", "stop")
    )
    parser.add_argument("--api", action="store_true", help="Include the API and background workers")
    parser.add_argument(
        "--llm", choices=("gguf", "vllm"), help="Include the API and local Qwen server"
    )
    parser.add_argument("--project", default="archguard")
    parser.add_argument("--port", type=int, default=os.getenv("ARCHGUARD_PORT", "8088"))
    args = parser.parse_args()
    default_root = Path.home() / ".config" / "archguard" / args.project
    root = Path(os.getenv("ARCHGUARD_SECRETS_DIR", str(default_root)))
    try:
        execute(args.action, args.project, root, args.port, api=args.api, llm=args.llm)
    except subprocess.CalledProcessError as exc:
        print(f"Compose or Docker failed (exit {exc.returncode})", file=sys.stderr)
        return 1
    except (OSError, StackError, HTTPException, ValueError, subprocess.TimeoutExpired) as exc:
        print(f"ArchGuard: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
