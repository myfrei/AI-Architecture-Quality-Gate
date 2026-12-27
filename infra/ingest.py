"""Local operator CLI. Only 'prepare' needs an internet connection."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any
from uuid import UUID

INFRA = Path(__file__).resolve().parent
REPO = INFRA.parent
sys.path.insert(0, str(REPO / "backend"))
sys.path.insert(0, str(REPO))

from infra.stack import StackError, check_secrets  # noqa: E402

from archguard.ingest.config import (  # noqa: E402
    MAX_BATCH,
    MODEL_HASHES,
    MODEL_REVISION,
    ROUTE_SOURCES,
)
from archguard.retrieval.config import RERANK_HASHES, RERANK_REVISION, RERANK_URLS  # noqa: E402

IMAGE = "archguard-ingest:local"
MODEL = Path.home() / ".cache" / "archguard" / "multilingual-e5-small" / MODEL_REVISION
RERANKER = Path.home() / ".cache" / "archguard" / "mmarco" / RERANK_REVISION


def checksum(path: Path) -> str:
    sha = hashlib.sha256()
    with path.open("rb") as stream:
        for buf in iter(lambda: stream.read(1024 * 1024), b""):
            sha.update(buf)
    return sha.hexdigest()


def ensure_artifacts(root: Path, hashes: dict[str, str], urls: dict[str, str]) -> None:
    root.mkdir(parents=True, exist_ok=True)
    for name, expected in hashes.items():
        dest = root / name
        if not dest.exists():
            with tempfile.NamedTemporaryFile(dir=root) as tmp:
                subprocess.run(
                    [
                        "curl",
                        "--disable",
                        "--proto",
                        "=https",
                        "--location",
                        "--fail",
                        "--retry",
                        "2",
                        "--output",
                        tmp.name,
                        urls[name],
                    ],
                    check=True,
                    timeout=1800,
                )
                if checksum(Path(tmp.name)) != expected:
                    raise ValueError("Invalid model")
                os.link(tmp.name, dest)
        if dest.is_symlink() or checksum(dest) != expected:
            raise ValueError("Invalid model")


def prepare() -> None:
    base = f"https://huggingface.co/intfloat/multilingual-e5-small/resolve/{MODEL_REVISION}/onnx"
    ensure_artifacts(MODEL, MODEL_HASHES, {name: f"{base}/{name}" for name in MODEL_HASHES})
    ensure_artifacts(RERANKER, RERANK_HASHES, RERANK_URLS)
    subprocess.run(
        ["docker", "build", "--tag", IMAGE, str(INFRA / "ingest")], check=True, timeout=1800
    )


def job(project: str, *args: str, data: bytes = b"") -> dict[str, Any]:
    if not re.fullmatch("[a-z0-9][a-z0-9_-]{0,47}", project) or len(data) > MAX_BATCH:
        raise ValueError("Invalid job")
    root = Path(
        os.environ.get("ARCHGUARD_SECRETS_DIR", Path.home() / ".config" / "archguard" / project)
    )
    if not root.is_absolute() or root.resolve().is_relative_to(REPO):
        raise ValueError("Invalid secrets location")
    check_secrets(root)
    if not MODEL.is_dir():
        raise ValueError("Run prepare first")
    network = subprocess.check_output(
        ["docker", "network", "inspect", project + "_data", "--format", "{{.Internal}}"], timeout=15
    )
    if network.strip() != b"true":
        raise ValueError("Data network is not internal")
    service = {
        "register": "registrar",
        "status": "publisher",
        "publish": "publisher",
        "prune-indexes": "publisher",
        "prune-objects": "object-cleaner",
        "review": "reviewer",
    }[args[0]]
    if service == "reviewer" and not RERANKER.is_dir():
        raise ValueError("Missing local reranker")
    result = subprocess.run(
        [
            "docker",
            "compose",
            "--project-name",
            project,
            "--file",
            "compose.yaml",
            "--file",
            "ingest/compose.yaml",
            "--file",
            "api/compose.yaml",
            "run",
            "--rm",
            "-T",
            "--no-deps",
            "--pull",
            "never",
            service,
            *args,
        ],
        input=data,
        stdout=subprocess.PIPE,
        timeout=300,
        env=dict(
            os.environ,
            ARCHGUARD_SECRETS_DIR=str(root),
            ARCHGUARD_MODEL_DIR=str(MODEL),
            ARCHGUARD_RERANK_DIR=str(RERANKER),
            # One-shot CLI tasks do not operate the optional inference service.
            COMPOSE_IGNORE_ORPHANS="true",
        ),
        cwd=INFRA,
        check=True,
    )
    return dict(json.loads(result.stdout))


def decode(key: str, raw: bytes) -> dict[str, Any]:
    result = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "-i",
            "--pull",
            "never",
            "--read-only",
            "--network",
            "none",
            "--tmpfs",
            "/tmp:rw,noexec,size=128m",
            "--memory",
            "1g",
            "--cpus",
            "2",
            "--pids-limit",
            "64",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--user",
            "65532:65532",
            "--volume",
            str(REPO / "backend") + ":/app/backend:ro",
            IMAGE,
            "extract",
            key,
        ],
        input=raw,
        stdout=subprocess.PIPE,
        check=True,
        timeout=120,
    )
    output = json.loads(result.stdout)
    if output["sha256"] != hashlib.sha256(raw).hexdigest():
        raise ValueError("Source changed")
    return dict(output)


def ingest(
    project: str, source: Path, versions: list[str], *, complete_routes: bool = False
) -> dict[str, Any]:
    from archguard.projects.package import EXTRACTORS, load

    package, documents = load(source)
    keys = package.sources
    revisions: dict[str, int] = {}
    for item in versions:
        key, _, number = item.partition("=")
        if key not in keys or key in revisions or not 1 <= int(number) <= 2147483647:
            raise ValueError("Invalid revision")
        revisions[key] = int(number)
    entries = []
    for key in keys:
        raw = documents[key]
        role = EXTRACTORS[keys[key]["extractor"]]
        result = decode(role, raw)
        entries.append(
            {
                **result,
                "key": key,
                "source": base64.b64encode(raw).decode(),
                "revision": revisions.get(key, 1),
                "complete": complete_routes and role in ROUTE_SOURCES,
            }
        )
    draft = job(project, "register", package.project_id, data=json.dumps(entries).encode())
    root = Path.home() / ".local" / "share" / "archguard" / project / package.project_id
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    previews = Path(tempfile.mkdtemp(prefix="review-", dir=root))
    for entry in entries:
        rows = draft["documents"][entry["key"]]["rows"]
        if len(rows) != len(entry["candidates"]):
            raise ValueError("Missing evidence")
        for index, row in enumerate(rows):
            original = entry["candidates"][index]
            crop = base64.b64decode(original["crop"], validate=True)
            sha = hashlib.sha256(crop).hexdigest()
            if sha != row["crop_hash"] or row["fact"] != original["fact"]:
                raise ValueError("Evidence mismatch")
            (previews / (sha + ".png")).write_bytes(crop)
    (previews / "manifest.json").write_text(
        json.dumps(draft, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return {"previews": str(previews), **draft}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", default="archguard")
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("prepare")
    commands.add_parser("status").add_argument("--project-id", required=True)
    gc = commands.add_parser("gc", help="Plan a bounded cleanup, then apply its exact digest")
    target = gc.add_mutually_exclusive_group(required=True)
    target.add_argument("--project-id", help="Retired or abandoned remote indexes in one project")
    target.add_argument("--objects", action="store_true", help="Unreferenced files across projects")
    gc.add_argument("--days", type=int, default=30)
    gc.add_argument("--apply", metavar="PLAN_SHA256")
    upload = commands.add_parser("import")
    upload.add_argument("--package", type=Path, required=True)
    upload.add_argument("--revision", action="append", default=[], metavar="KEY=N")
    upload.add_argument(
        "--complete-routes",
        action="store_true",
        help="Attest exhaustive subscription and write registries in this draft",
    )
    publish = commands.add_parser("publish")
    publish.add_argument("--project-id", required=True)
    publish.add_argument("--confirm", required=True, metavar="SHA256")
    publish.add_argument("--previous", required=True, metavar="UUID|first")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        if args.action == "prepare":
            prepare()
            return 0
        if args.action == "import":
            result = ingest(
                args.project, args.package, args.revision, complete_routes=args.complete_routes
            )
        elif args.action == "gc":
            if not 1 <= args.days <= 3650 or (
                args.apply is not None and not re.fullmatch("[a-f0-9]{64}", args.apply)
            ):
                parser.error("Expected 1..3650 days and the complete plan SHA-256")
            target_args = ("prune-objects",) if args.objects else ("prune-indexes", args.project_id)
            result = job(args.project, *target_args, str(args.days), args.apply or "plan")
        elif args.action == "publish":
            if not re.fullmatch("[0-9a-f]{64}", args.confirm):
                parser.error("Expected the complete batch SHA-256")
            previous = "first" if args.previous == "first" else str(UUID(args.previous))
            result = job(args.project, "publish", args.project_id, args.confirm, previous)
        else:
            result = job(args.project, "status", args.project_id)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        StackError,
        subprocess.SubprocessError,
    ) as exc:
        print("ArchGuard:", args.action, "failed", type(exc).__name__, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
