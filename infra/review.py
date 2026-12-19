"""Run a local review against an already published project projection."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import NoReturn

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from infra.ingest import job  # noqa: E402
from infra.stack import StackError  # noqa: E402


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        self.exit(4, "INVALID_ARGUMENTS\n")


def main() -> int:
    parser = _Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--scope", choices=("TEAM", "FULL"), default="TEAM")
    parser.add_argument("--project", default="archguard")
    parser.add_argument("--project-id", required=True)
    args = parser.parse_args()
    data = sys.stdin.buffer.read(512 * 1024 + 1)
    if len(data) > 512 * 1024:
        print("INVALID_REQUEST", file=sys.stderr)
        return 3
    try:
        result = job(args.project, "review", args.scope, args.project_id, data=data)
        code = {"PASS": 0, "BLOCK": 1, "REVIEW": 2}[result["verdict"]]
    except subprocess.CalledProcessError as exc:
        return 3 if exc.returncode == 3 else 4
    except (OSError, ValueError, KeyError, TypeError, StackError, subprocess.SubprocessError):
        print("REVIEW_JOB_UNAVAILABLE", file=sys.stderr)
        return 4
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return code


if __name__ == "__main__":
    sys.exit(main())
