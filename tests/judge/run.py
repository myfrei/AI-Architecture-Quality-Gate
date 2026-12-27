"""Run a second, isolated CPU model on a fixed, synthetic benchmark."""

import argparse
import json
import os
import subprocess
import time
from pathlib import Path
from uuid import uuid4

from infra.generation import Serving
from tests.judge import fields
from tests.judge.score import (
    ENGINE,
    LABELS,
    MODEL,
    REVISION,
    ROOT,
    WEIGHTS,
    Pair,
    Row,
    calculate,
    pairs,
)
from tests.load.score import require

JUDGE = Serving(MODEL, REVISION, WEIGHTS, ENGINE)


def infer(container: str, request: Row) -> Row:
    response = subprocess.run(
        [
            "docker",
            "exec",
            "-i",
            container,
            "curl",
            "-fsS",
            "--max-time",
            "60",
            "-H",
            "Content-Type: application/json",
            "--data-binary",
            "@-",
            "http://127.0.0.1:8080/v1/chat/completions",
        ],
        input=json.dumps(request).encode(),
        stdout=subprocess.PIPE,
        check=True,
        timeout=70,
    )
    (reply,) = json.loads(response.stdout)["choices"]
    require(reply["finish_reason"] == "stop", "Judge response truncated")
    return dict(json.loads(reply["message"]["content"]))


def observe(container: str, pair: Pair, reverse: bool) -> Row:
    result = infer(container, pair.request(reverse))
    require(set(result) == {"choice"} and result["choice"] in LABELS, "Unexpected judge response")
    return {
        "case": pair.case,
        "task": pair.task,
        "reverse": reverse,
        "prompt_sha256": pair.digest(reverse),
        "choice": result["choice"],
    }


def run(folder: Path, *, extract: bool = False) -> Row:
    tasks = fields.tasks(folder) if extract else pairs(folder)
    JUDGE.verify()
    container = "archguard-judge-" + uuid4().hex
    filename = next(iter(WEIGHTS))
    subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "-d",
            "--name",
            container,
            "--pull",
            "never",
            "--network",
            "none",
            "--read-only",
            "--tmpfs",
            "/tmp:rw,noexec,size=128m",
            "--security-opt",
            "no-new-privileges",
            "--cap-drop",
            "ALL",
            "--user",
            f"{os.getuid()}:{os.getgid()}",
            "--memory",
            "4g",
            "--pids-limit",
            "128",
            "--cpus",
            "4",
            "--mount",
            f"type=bind,src={JUDGE.directory},dst=/weights,readonly",
            ENGINE,
            "--model",
            f"/weights/{filename}",
            "--alias",
            "judge",
            "--host",
            "127.0.0.1",
            "--port",
            "8080",
            "--threads",
            "4",
            "--parallel",
            "1",
            "--ctx-size",
            "4096",
            "--no-webui",
            "--no-slots",
            "--no-cache-prompt",
            "--cache-ram",
            "0",
            "--log-disable",
        ],
        stdout=subprocess.DEVNULL,
        check=True,
        timeout=60,
    )
    rows = []
    try:
        for _ in range(90):
            if not subprocess.run(
                [
                    "docker",
                    "exec",
                    container,
                    "curl",
                    "-fs",
                    "--max-time",
                    "2",
                    "http://127.0.0.1:8080/health",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=6,
            ).returncode:
                break
            if subprocess.run(
                ["docker", "inspect", container],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
            ).returncode:
                raise RuntimeError(
                    "Judge exited at startup. Check the mounted model and CPU memory."
                )
            time.sleep(1)
        else:
            raise TimeoutError("Local judge unavailable")
        for task in tasks:
            if extract:
                values = infer(container, fields.request(task))
                fields.validate(values)
                rows.append(
                    {
                        "case": task.case,
                        "task": task.task,
                        "prompt_sha256": fields.digest(task),
                        "values": values,
                    }
                )
            else:
                for reverse in (False, True):
                    rows.append(observe(container, task, reverse))
            print(task.case, task.task, flush=True)
    finally:
        subprocess.run(
            ["docker", "stop", "-t", "5", container],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=20,
            check=False,
        )
    record: Row = {
        "model": MODEL,
        "revision": REVISION,
        "weights": WEIGHTS,
        "engine": ENGINE,
        "rows": rows,
    }
    record["summary"] = (fields.calculate if extract else calculate)(folder, record)
    return record


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument(
        "--fields", action="store_true", help="Copy fields without supplying the reference answer"
    )
    cli.add_argument("--folder", type=Path, default=ROOT)
    group = cli.add_mutually_exclusive_group(required=True)
    group.add_argument(
        "--prepare", action="store_true", help="Download the pinned public weights and server image"
    )
    group.add_argument("--out", type=Path, help="New file for an offline run")
    args = cli.parse_args()
    if args.prepare:
        JUDGE.prepare()
    else:
        require(not args.out.exists() and args.out.parent.is_dir(), "Choose an unused path")
        observation = run(args.folder, extract=args.fields)
        with args.out.open("x") as target:
            json.dump(observation, target, ensure_ascii=False, indent=2)
            target.write("\n")
        print(json.dumps(observation["summary"], indent=2))
