"""Run a fixed local comparison or rescore the saved categories without Docker."""

from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from examples.quiz.request import build, digest  # noqa: E402
from examples.quiz.score import CASES, FACTS, fixture_hash, target_hash  # noqa: E402
from tests.evaluation.protocol import MODES, SCHEMA, SYSTEM, fingerprint  # noqa: E402
from tests.evaluation.score import score  # noqa: E402


def pilot() -> dict[str, str]:
    """Unscored example distinct from the twelve test patches."""
    base = json.loads((ROOT / "examples/quiz/quiz.json").read_text())["base_files"]
    path = "services/quiz/update.sql"
    after = "UPDATE quiz.attempt SET score = 17"
    diff = difflib.unified_diff(
        [base[path] + "\n"], [after + "\n"], fromfile="a/" + path, tofile="b/" + path
    )
    return {
        "project_id": "quiz",
        "base_sha": digest(base),
        "head_sha": digest({**base, path: after}),
        "diff": "".join(diff),
        "task": "Проверить изменение балла.",
    }


def batch() -> dict[str, Any]:
    return {
        "requests": [pilot(), *(build(key) for key in CASES)],
        "snapshot": {fingerprint(fact): alias for alias, fact in FACTS.items()},
    }


def evidence() -> dict[str, Any]:
    from infra.generation import PROFILES
    from infra.ingest import MODEL, RERANKER

    serving = PROFILES["gguf"]
    return {
        "fixtures_sha256": fixture_hash(),
        "targets_sha256": target_hash(),
        "input_sha256": fingerprint(batch()),
        "prompt_sha256": fingerprint([SYSTEM, SCHEMA]),
        "scope": "FULL",
        "modes": list(MODES),
        "sample_size": len(CASES),
        "model": serving.model,
        "revision": serving.revision,
        "weights": serving.hashes,
        "serving": serving.image,
        "e5_revision": MODEL.name,
        "reranker_revision": RERANKER.name,
        "temperature": 0,
        "max_tokens": 384,
        "context": 4096,
        "trial_sha256": trial_digest(),
    }


def _docker(*args: str) -> str:
    return subprocess.check_output(["docker", *args], text=True, timeout=20).strip()


def _write(path: Path, text: str) -> None:
    with path.open("x", encoding="utf-8") as file:
        file.write(text + "\n")


def trial_digest(*, historical: bool = False) -> str:
    # Each archived digest covers the exact pair of client and trial sources used together.
    archive = ROOT / "examples/quiz"
    return fingerprint(
        [
            p.read_text(encoding="utf-8")
            for p in (
                archive / "trial.baseline.txt"
                if historical
                else Path(__file__).with_name("trial.py"),
                Path(__file__).with_name("protocol.py"),
                archive / "generation.baseline.txt"
                if historical
                else ROOT / "backend/archguard/agent/generation.py",
                ROOT / "infra/agent/gguf.yaml",
            )
        ]
    )


def collect(project: str, output: Path) -> dict[str, Any]:
    from infra.generation import PROFILES
    from infra.ingest import MODEL, RERANKER

    if not re.fullmatch("[a-z0-9][a-z0-9_-]{0,47}", project):
        raise ValueError("Invalid project")
    root = Path(os.getenv("ARCHGUARD_SECRETS_DIR", Path.home() / ".config" / "archguard" / project))
    if not root.is_absolute() or root.resolve().is_relative_to(ROOT):
        raise ValueError("Credentials must stay outside the repository")
    for suffix in ("data", "inference"):
        if (
            _docker("network", "inspect", project + "_" + suffix, "--format", "{{.Internal}}")
            != "true"
        ):
            raise ValueError("Expected private networks")
    serving = PROFILES["gguf"]
    serving.verify()
    llm = _docker(
        "ps",
        "-q",
        "--filter",
        f"label=com.docker.compose.project={project}",
        "--filter",
        "label=com.docker.compose.service=llm",
        "--filter",
        "health=healthy",
    )
    if not re.fullmatch("[0-9a-f]{12,64}", llm):
        raise ValueError("A single healthy GGUF service is required")
    image = _docker("inspect", "--format", "{{.Config.Image}}", llm)
    if image.partition("@")[2] != serving.image.partition("@")[2] and (
        _docker("inspect", "--format", "{{.Image}}", llm)
        != _docker("image", "inspect", "--format", "{{.Id}}", serving.image)
    ):
        raise ValueError("Unexpected inference image")
    args = json.loads(_docker("inspect", "--format", "{{json .Config.Cmd}}", llm))
    if args[args.index("--ctx-size") + 1] != "4096" or args[
        args.index("--model") + 1
    ] != "/weights/" + next(iter(serving.hashes)):
        raise ValueError("Unexpected context or weights")
    frozen = evidence()
    output.mkdir(parents=True, exist_ok=False)
    _write(output / "manifest.json", json.dumps(frozen, indent=2, sort_keys=True))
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
            "evaluation/compose.yaml",
            "run",
            "--rm",
            "-T",
            "--no-deps",
            "--pull",
            "never",
            "reviewer",
        ],
        input=json.dumps(batch()).encode(),
        stdout=subprocess.PIPE,
        timeout=1500,
        check=True,
        env=dict(
            os.environ,
            ARCHGUARD_SECRETS_DIR=str(root),
            ARCHGUARD_MODEL_DIR=str(MODEL),
            ARCHGUARD_RERANK_DIR=str(RERANKER),
            COMPOSE_IGNORE_ORPHANS="true",
        ),
        cwd=ROOT / "infra",
    )
    if frozen != evidence():
        raise ValueError("Benchmark inputs or configuration changed during the experiment")
    rows = [
        {"case": case, **json.loads(raw)}
        for case, raw in zip(
            (key for key in CASES for _ in MODES), result.stdout.splitlines(), strict=True
        )
    ]
    metrics = score(rows)
    _write(
        output / "observations.jsonl", "\n".join(json.dumps(row, sort_keys=True) for row in rows)
    )
    _write(output / "metrics.json", json.dumps(metrics, indent=2, sort_keys=True))
    return metrics


def recalculate(directory: Path) -> dict[str, Any]:
    meta = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    current = evidence()
    if meta != current and meta != {**current, "trial_sha256": trial_digest(historical=True)}:
        raise ValueError("Benchmark mismatch")
    with (directory / "observations.jsonl").open(encoding="utf-8") as file:
        return score([json.loads(line) for line in file])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    choice = parser.add_mutually_exclusive_group(required=True)
    choice.add_argument("--project")
    choice.add_argument("--recalculate", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if bool(args.project) != bool(args.output):
        parser.error("--project and --output must be used together")
    results = collect(args.project, args.output) if args.project else recalculate(args.recalculate)
    print(json.dumps(results, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
