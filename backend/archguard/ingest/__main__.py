"""Internal worker protocol. The host chooses the least privileged job for each step."""

import json
import re
import signal
import sys
from typing import Any
from uuid import UUID

from archguard.json_input import STRICT_JSON

from .batch import Rejected
from .config import MAX_BATCH, MAX_BYTES, SOURCES


def run(args: list[str]) -> dict[str, Any]:
    match args:
        case ["extract", key] if key in SOURCES:
            signal.alarm(90)
            from .extract import extract

            return extract(key, sys.stdin.buffer.read(MAX_BYTES + 1))
        case ["register", project_id]:
            from .database import register

            raw = sys.stdin.buffer.read(MAX_BATCH + 1)
            if len(raw) > MAX_BATCH:
                raise Rejected("BATCH_TOO_LARGE")
            return register(project_id, STRICT_JSON.decode(raw.decode()))
        case ["publish", project_id, batch, previous] if re.fullmatch("[0-9a-f]{64}", batch):
            from .publish import publish

            return publish(project_id, batch, None if previous == "first" else str(UUID(previous)))
        case ["prune-indexes", project_id, days, apply]:
            from .storage import collect

            return collect(project_id, int(days), apply)
        case ["prune-objects", days, apply]:
            from .storage import collect

            return collect(None, int(days), apply)
        case ["status", project_id]:
            from .database import connect, head

            with connect("ingest") as db:
                return head(db, project_id)
        case _:
            raise Rejected("INVALID_ARGUMENTS")


def main() -> int:
    try:
        result = run(sys.argv[1:])
        print(json.dumps(result, allow_nan=False))
        return 0
    except Rejected as exc:
        print(str(exc), file=sys.stderr)
    except Exception as exc:
        # Never echo third-party exceptions containing SQL parameters, paths or source text.
        print("INGEST_FAILED", type(exc).__name__, file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
