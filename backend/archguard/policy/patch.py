"""Apply text patches to an immutable manifest using exact line positions."""

import re
from collections import deque
from collections.abc import Mapping

from .models import FileChange, InvalidInput

MAX_DIFF_BYTES = 65_536
MAX_FILES = 20
MAX_CHANGED_LINES = 500

_COMPONENT = re.compile(r"[A-Za-z0-9_.-]+")
_INDEX = re.compile(r"index ([0-9a-f]{4,64})\.\.([0-9a-f]{4,64})(?: 100(?:644|755))?")
_HUNK = re.compile(
    r"@@ -([0-9]{1,10})(?:,([0-9]{1,10}))?"
    r" \+([0-9]{1,10})(?:,([0-9]{1,10}))? @@(?: .*)?"
)


def is_safe_path(path: str) -> bool:
    """Only unambiguous, unquoted, relative manifest paths are accepted."""
    return (
        isinstance(path, str)
        and 0 < len(path) <= 256
        and all(
            part.lower() not in {".", "..", ".git"} and _COMPONENT.fullmatch(part)
            for part in path.split("/")
        )
    )


def _take(lines: deque[str]) -> str:
    if not lines:
        raise InvalidInput("INVALID_DIFF")
    return lines.popleft()


def _read_path(lines: deque[str]) -> str:
    first = _take(lines)
    git_header = None
    if first.startswith("diff --git "):
        git_header = first
        first = _take(lines)
        if first.startswith("index "):
            index = _INDEX.fullmatch(first)
            if not index or any(not oid.strip("0") for oid in index.groups()):
                raise InvalidInput("INVALID_DIFF")
            first = _take(lines)

    path = first.removeprefix("--- a/")
    if not first.startswith("--- a/") or not is_safe_path(path):
        raise InvalidInput("INVALID_DIFF")
    if _take(lines) != f"+++ b/{path}":
        raise InvalidInput("INVALID_DIFF")
    if git_header is not None and git_header != f"diff --git a/{path} b/{path}":
        raise InvalidInput("INVALID_DIFF")
    return path


def _range(start: str, count: str | None) -> tuple[int, int]:
    size = int(count) if count is not None else 1
    # A zero-length range starts immediately after the numbered line.
    offset = int(start) - 1 if size else int(start)
    return offset, offset + size


def _apply_file(path: str, before: str, lines: deque[str], budget: int) -> FileChange:
    original = before.split("\n")
    output: list[str] = []
    added: list[int] = []
    removed: list[int] = []
    cursor = 0

    while lines and lines[0].startswith("@@ "):
        header = _HUNK.fullmatch(_take(lines))
        if not header:
            raise InvalidInput("INVALID_DIFF")
        start, end = _range(header[1], header[2])
        new_start, new_end = _range(header[3], header[4])
        if start < cursor or end > len(original) or new_start != len(output) + start - cursor:
            raise InvalidInput("INVALID_DIFF")

        output.extend(original[cursor:start])
        cursor = start
        while cursor < end or len(output) < new_end:
            row = _take(lines)
            if not row or row[0] not in " +-":
                raise InvalidInput("INVALID_DIFF")
            marker, content = row[0], row[1:]
            if marker != "+":
                if cursor >= end or original[cursor] != content:
                    raise InvalidInput("INVALID_DIFF")
                cursor += 1
            if marker != "-":
                if len(output) >= new_end:
                    raise InvalidInput("INVALID_DIFF")
                output.append(content)
            if marker == "+":
                added.append(len(output))
            elif marker == "-":
                removed.append(cursor)
            if len(added) + len(removed) > budget:
                raise InvalidInput("DIFF_LIMIT")
        if original[start:end] == output[new_start:new_end]:
            raise InvalidInput("INVALID_DIFF")

    output.extend(original[cursor:])
    if not output or original == output:
        raise InvalidInput("INVALID_DIFF")
    return FileChange(path, before, "\n".join(output), tuple(added), tuple(removed))


def apply_patch(base_files: Mapping[str, str], diff: str) -> tuple[FileChange, ...]:
    """Apply a complete unified diff. Manifest values omit one final LF."""
    if not isinstance(diff, str):
        raise InvalidInput("INVALID_DIFF")
    if len(diff) > MAX_DIFF_BYTES:
        raise InvalidInput("DIFF_LIMIT")
    try:
        if len(diff.encode("utf-8")) > MAX_DIFF_BYTES:
            raise InvalidInput("DIFF_LIMIT")
    except UnicodeEncodeError:
        raise InvalidInput("INVALID_DIFF") from None
    if not diff.endswith("\n") or "\x00" in diff or "\r" in diff:
        raise InvalidInput("INVALID_DIFF")

    lines = deque(diff[:-1].split("\n"))
    changes: dict[str, FileChange] = {}
    remaining = MAX_CHANGED_LINES
    while lines:
        if len(changes) >= MAX_FILES:
            raise InvalidInput("DIFF_LIMIT")
        path = _read_path(lines)
        if path not in base_files:
            raise InvalidInput("UNKNOWN_PATH")
        if path in changes:
            raise InvalidInput("INVALID_DIFF")
        change = _apply_file(path, base_files[path], lines, remaining)
        changes[path] = change
        remaining -= len(change.added_lines) + len(change.removed_lines)
    return tuple(changes.values())
