"""Local Compose lifecycle. Runtime operations never fetch images."""

from __future__ import annotations

import argparse
import base64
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
DATA_SERVICES = ("postgres", "neo4j", "qdrant", "graph-reader")
MONITORED = ("collector", "jaeger", "prometheus", "grafana")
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


def operator_headers(root: Path, *, initialize: bool = False) -> dict[str, str]:
    """Keep the random operator password on the host. Nginx receives only the verifier."""
    private_path(root, 0o700, directory=True)
    password = root / "monitor.password"
    verifier = root / "monitor.htpasswd"
    if initialize and not any(os.path.lexists(p) for p in (password, verifier)):
        token = secrets.token_hex(32).encode()
        salt = secrets.token_bytes(16)
        digest = hashlib.sha1(token + salt).digest()
        entry = b"operator:{SSHA}" + base64.b64encode(digest + salt)
        for path, data in ((password, token), (verifier, entry)):
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "wb") as stream:
                stream.write(data + b"\n")
    for path in (password, verifier):
        private_path(path, 0o600)
    token = password.read_bytes().removesuffix(b"\n")
    entry = verifier.read_bytes()
    if not re.fullmatch(rb"[0-9a-f]{64}", token) or not re.fullmatch(
        rb"operator:\{SSHA\}[A-Za-z0-9+/]{48}\n", entry
    ):
        raise StackError("Invalid operator credentials")
    raw = base64.b64decode(entry.partition(b"}")[2])
    if not secrets.compare_digest(raw[:20], hashlib.sha1(token + raw[20:]).digest()):
        raise StackError("Operator credentials differ")
    return {"Authorization": "Basic " + base64.b64encode(b"operator:" + token).decode()}


def verify_services(
    rows: list[dict[str, Any]],
    project: str,
    port: int,
    *,
    api: bool = False,
    inference: bool = False,
    monitor_port: int | None = None,
    gpu: bool = False,
) -> None:
    required = {*DATA_SERVICES, "gateway"}
    if api:
        required.update(API_SERVICES)
    if inference:
        required.add("llm")
    if monitor_port:
        required.update((*MONITORED, "monitor"))
    if gpu:
        required.add("gpu")
    if {r["Service"] for r in rows} != required or len(rows) != len(required):
        raise StackError("Expected one healthy container for each service")
    for row in rows:
        service = row["Service"]
        # The monitor's healthcheck probes all four internal upstreams.
        healthy = row.get("Health") == "healthy" or (service in MONITORED and not row.get("Health"))
        if row["State"] != "running" or not healthy:
            raise StackError(f"{service} is not healthy")
        network = "control" if service == "gateway" else "data"
        expected_network = "none" if service == "decoder" else f"{project}_{network}"
        expected = {expected_network}
        if service in {"graph-reader", "neo4j"}:
            expected = {f"{project}_graph"}
        elif service == "publication-worker":
            expected.add(f"{project}_graph")
        elif service == "llm":
            expected = {f"{project}_inference"}
        elif inference and service == "review-worker":
            expected.add(f"{project}_inference")
        if monitor_port:
            if service in {"api", "review-worker"}:
                expected.add(f"{project}_telemetry")
            elif service == "gpu":
                expected = {f"{project}_telemetry"}
            elif service == "monitor":
                expected = {f"{project}_control", f"{project}_monitoring"}
            elif service in MONITORED:
                expected = {f"{project}_monitoring"}
                if service in {"collector", "prometheus"}:
                    expected.add(f"{project}_telemetry")
        if set(row["Networks"].split(",")) != expected:
            raise StackError(f"Unexpected network for {service}")
        ports = [
            (p["URL"], p["PublishedPort"], p["TargetPort"], p["Protocol"])
            for p in row.get("Publishers") or []
            if p.get("PublishedPort")
        ]
        expected_ports = [("127.0.0.1", port, 8088, "tcp")] if service == "gateway" else []
        if service == "monitor" and monitor_port:
            expected_ports = [("127.0.0.1", monitor_port, 8089, "tcp")]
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
            conn.request("GET", "/v2/projects")
            denial = conn.getresponse()
            if (
                denial.status != 401
                or "no-store" not in denial.getheader("Cache-Control", "")
                or json.loads(denial.read(1024)).get("code") != "UNAUTHENTICATED"
            ):
                raise StackError("Expected an authentication challenge from the API")
    finally:
        conn.close()


def probe_monitor(port: int, root: Path) -> None:
    headers = operator_headers(root)
    for path in ("/grafana/api/health", "/jaeger/api/v3/services", "/prometheus/-/ready"):
        for auth, expected in (({}, 401), (headers, 200)):
            conn = HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                conn.request("GET", path, headers=auth)
                if conn.getresponse().status != expected:
                    raise StackError(f"Unexpected operator response for {path}")
            finally:
                conn.close()


def execute(
    action: str,
    project: str,
    root: Path,
    port: int,
    *,
    api: bool = False,
    llm: str | None = None,
    monitor_port: int | None = None,
) -> None:
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,47}", project) or not 1 <= port <= 65535:
        raise StackError("Invalid project name or port")
    if not root.is_absolute() or root.resolve().is_relative_to(INFRA.parent):
        raise StackError("Use an absolute secrets directory outside the repository")
    env = dict(os.environ, ARCHGUARD_SECRETS_DIR=str(root), ARCHGUARD_PORT=str(port))
    gpu = monitor_port is not None and llm == "vllm"
    if monitor_port is not None:
        if not 1 <= monitor_port <= 65535 or port == monitor_port:
            raise StackError("Invalid or conflicting monitor port")
        env.update(
            ARCHGUARD_MONITOR_PORT=str(monitor_port),
            ARCHGUARD_OPERATOR_UID=f"{os.getuid()}:{os.getgid()}",
        )
    api = api or llm is not None or monitor_port is not None
    if api and env.get("ARCHGUARD_DECODER_SLOTS", "1") not in {"1", "2"}:
        raise StackError("Choose one or two decoder slots")
    if api or action == "prepare":
        sys.path.insert(0, str(INFRA.parent))
        from infra.ingest import MODEL, RERANKER, prepare

        if llm is not None:
            from infra.generation import AWQ_KERNELS, PROFILES

            if llm not in PROFILES:
                raise StackError("Unsupported LLM profile")
            if (
                llm == "vllm"
                and env.setdefault("ARCHGUARD_AWQ_KERNEL", "awq_marlin") not in AWQ_KERNELS
            ):
                raise StackError("ARCHGUARD_AWQ_KERNEL must be awq or awq_marlin")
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
                subprocess.run(
                    [
                        "docker",
                        "build",
                        "--pull=false",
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
            *(("--file", "observability/compose.yaml") if monitor_port else ()),
            *(("--file", "observability/gpu.yaml") if gpu else ()),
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
        if monitor_port:
            operator_headers(root, initialize=True)
        print(f"Credentials ready in {root}")
        return
    if action in {"up", "stop"}:
        services = compose("ps", "--services", capture=True).splitlines()
        if not monitor_port and set(services).intersection((*MONITORED, "monitor")):
            raise StackError("This project includes monitoring. Repeat with --observability.")
        if not gpu and "gpu" in services:
            raise StackError("This project includes GPU monitoring. Repeat with --llm vllm.")
        if not llm and "llm" in services:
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
        services_to_pull = [*DATA_SERVICES, "sql", "vectors"]
        if not api:
            services_to_pull.append("gateway")
        if monitor_port:
            services_to_pull.extend((*MONITORED, "monitor"))
        compose("--profile", "tools", "pull", "--policy", "missing", *services_to_pull)
        return

    check_secrets(root)
    if monitor_port:
        operator_headers(root)
    if action == "up":
        compose("up", "-d", "--wait", "--wait-timeout", "150", "--pull", "never", *DATA_SERVICES)
    expected = hashlib.sha256((root / "neo4j_auth").read_bytes()).hexdigest()
    mounted = compose("exec", "-T", "neo4j", "sha256sum", "/run/auth/neo4j", capture=True)
    if not secrets.compare_digest(expected, mounted.partition(" ")[0]):
        raise StackError("Neo4j credentials differ from the running container")
    mode = "init" if action == "up" else "check"
    job = ("run", "--rm", "-T", "--no-deps", "--pull", "never")
    compose(*job, "sql", mode)
    compose("exec", "-T", "neo4j", "bash", "/opt/schema/run.sh", mode)
    names = compose(
        "exec",
        "-T",
        "postgres",
        "sh",
        "-ec",
        'export PGPASSWORD="$(cat /run/secrets/pg_admin)"; exec psql -XqAt -h 127.0.0.1 -U postgres -d archguard -c "SELECT collection_name FROM archguard.scope ORDER BY collection_name"',
        capture=True,
    ).splitlines()
    compose(*job, "vectors", mode, *names)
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
            *((*MONITORED, "monitor") if monitor_port else ()),
            *(("gpu",) if gpu else ()),
        )
    status = compose("ps", "--format", "json", capture=True)
    verify_services(
        [json.loads(s) for s in status.splitlines() if s],
        project,
        port,
        api=api,
        inference=bool(llm),
        monitor_port=monitor_port,
        gpu=gpu,
    )
    private = ["data", "graph"]
    if llm:
        private.append("inference")
    if monitor_port:
        private.extend(("telemetry", "monitoring"))
    for network in private:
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
    if monitor_port:
        probe_monitor(monitor_port, root)
        print(f"Operator: OK  http://127.0.0.1:{monitor_port}/")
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
    parser.add_argument("--observability", action="store_true", help="Include API and monitoring")
    parser.add_argument("--monitor-port", type=int, default=16686)
    parser.add_argument("--port", type=int, default=os.getenv("ARCHGUARD_PORT", "8088"))
    args = parser.parse_args()
    default_root = Path.home() / ".config" / "archguard" / args.project
    root = Path(os.getenv("ARCHGUARD_SECRETS_DIR", str(default_root)))
    try:
        execute(
            args.action,
            args.project,
            root,
            args.port,
            api=args.api,
            llm=args.llm,
            monitor_port=args.monitor_port if args.observability else None,
        )
    except subprocess.CalledProcessError as exc:
        print(f"Compose or Docker failed (exit {exc.returncode})", file=sys.stderr)
        return 1
    except (OSError, StackError, HTTPException, ValueError, subprocess.TimeoutExpired) as exc:
        print(f"ArchGuard: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
