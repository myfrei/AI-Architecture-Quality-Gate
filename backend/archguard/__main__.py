import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path
from typing import BinaryIO, NoReturn

from .json_input import STRICT_JSON
from .policy import InvalidInput, TrustedManifest, evaluate
from .policy.manifest import MAX_MANIFEST_BYTES

_MAX_REQUEST_BYTES = 512 * 1024
_EXIT_CODES = {"PASS": 0, "BLOCK": 1, "REVIEW": 2}


def _read(stream: BinaryIO, limit: int) -> object:
    raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("Input too large")
    return STRICT_JSON.decode(raw.decode("utf-8"))


def _error(code: str, status: int) -> int:
    print(json.dumps({"error": code}), file=sys.stderr)
    return status


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise SystemExit(_error("INVALID_ARGUMENTS", 4))


def main() -> int:
    parser = _Parser(
        allow_abbrev=False,
        description="Проверка изменения CDC. Один JSON-запрос подаётся на стандартный ввод.",
    )
    parser.add_argument("--manifest", type=Path, required=True, help="Доверенный манифест проекта")
    args = parser.parse_args()
    try:
        with args.manifest.open("rb") as stream:
            manifest = TrustedManifest.from_dict(_read(stream, MAX_MANIFEST_BYTES))
    except (OSError, ValueError, RecursionError):
        return _error("INVALID_MANIFEST", 4)

    try:
        request = _read(sys.stdin.buffer, _MAX_REQUEST_BYTES)
        report = evaluate(manifest, request)
    except InvalidInput as exc:
        return _error(exc.code, 3)
    except (OSError, ValueError, RecursionError):
        return _error("INVALID_REQUEST", 3)

    output = json.dumps(asdict(report), ensure_ascii=False, separators=(",", ":"))
    sys.stdout.buffer.write(output.encode("utf-8") + b"\n")
    return _EXIT_CODES[report.verdict]


if __name__ == "__main__":
    raise SystemExit(main())
