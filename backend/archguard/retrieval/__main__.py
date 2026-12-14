"""Worker protocol. The operator fixes the scope outside the review request."""

import json
import sys

from archguard.json_input import STRICT_JSON
from archguard.policy import InvalidInput

from .models import Unavailable
from .reviewer import Reviewer


def main() -> int:
    if len(sys.argv) != 4 or sys.argv[1] != "review" or sys.argv[2] not in ("TEAM", "FULL"):
        return 4
    try:
        raw = sys.stdin.buffer.read(512 * 1024 + 1)
        if len(raw) > 512 * 1024:
            raise ValueError
        request = STRICT_JSON.decode(raw.decode())
    except (ValueError, RecursionError):
        print("INVALID_REQUEST", file=sys.stderr)
        return 3
    try:
        report = Reviewer.active(sys.argv[3]).review(request, scope=sys.argv[2])
    except InvalidInput as exc:
        print(exc.code, file=sys.stderr)
        return 3
    except Unavailable as exc:
        print(str(exc), file=sys.stderr)
        return 4
    except Exception:
        print("RETRIEVAL_FAILED", file=sys.stderr)
        return 4
    print(json.dumps(report, ensure_ascii=False, allow_nan=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
