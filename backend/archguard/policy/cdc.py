import json
import re
from dataclasses import dataclass

from ..json_input import STRICT_JSON
from .models import CaptureDelta, CapturePolicy, FileChange, Finding

CONNECTOR_PATH = re.compile(r"cdc/([A-Za-z0-9_-]+)\.json")
_TABLE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\.[A-Za-z_][A-Za-z0-9_]*")
_TOPIC = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*")
_VALUE = re.compile(r"[^ \t\r\n]")


def is_table_name(value: str) -> bool:
    return _TABLE.fullmatch(value) is not None


@dataclass(frozen=True, slots=True)
class CaptureConfig:
    tables: dict[str, int]
    tables_known: bool
    topic: str
    topic_line: int
    issue: int | None


def _value_start(text: str, offset: int) -> int:
    match = _VALUE.search(text, offset)
    if match is None:
        raise ValueError("Missing JSON value")
    return match.start()


def read_capture(text: str) -> CaptureConfig:
    data = STRICT_JSON.decode(text)
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object")

    # Walk validated tokens to retain source lines even for escaped or repeated strings.
    tables: dict[str, int] = {}
    tables_known = False
    topic = ""
    topic_line = 1
    issues: list[int] = []
    cursor = 0
    line = 1
    last_start = 0
    for key, value in data.items():
        _, end = STRICT_JSON.raw_decode(text, text.index('"', cursor))
        start = _value_start(text, text.index(":", end) + 1)
        line += text.count("\n", last_start, start)
        last_start = start
        if key == "include" and isinstance(value, list) and value:
            tables_known = True
            cursor = start
            for entry in value:
                entry_start = _value_start(text, cursor + 1)
                _, end = STRICT_JSON.raw_decode(text, entry_start)
                cursor = _value_start(text, end)
                line += text.count("\n", last_start, entry_start)
                last_start = entry_start
                if isinstance(entry, str) and is_table_name(entry):
                    tables.setdefault(entry, line)
                else:
                    tables_known = False
                    issues.append(line)
        else:
            _, cursor = STRICT_JSON.raw_decode(text, start)
            if key == "topic" and isinstance(value, str) and _TOPIC.fullmatch(value):
                topic = value
                topic_line = line
            else:
                issues.append(line)
    if not {"include", "topic"} <= data.keys():
        issues.append(1)
    return CaptureConfig(tables, tables_known, topic, topic_line, min(issues, default=None))


def _uncertain(change: FileChange, issue: int | None = None) -> Finding:
    return Finding(
        "UNCERTAIN",
        change.path,
        change.target_line(issue),
        "Для проверки нужны однозначные списки таблиц и имена топиков в обеих версиях.",
    )


def evaluate_cdc(
    change: FileChange, policy: CapturePolicy, *, connector: str | None = None
) -> tuple[CaptureDelta | None, tuple[Finding, ...]]:
    if connector is None:
        match = CONNECTOR_PATH.fullmatch(change.path)
        if match is None:
            return None, (_uncertain(change),)
        connector = match[1]
    try:
        before = read_capture(change.before)
    except (ValueError, RecursionError):
        return None, (_uncertain(change),)
    try:
        after = read_capture(change.after)
    except json.JSONDecodeError as error:
        return None, (_uncertain(change, error.lineno),)
    except (ValueError, RecursionError):
        return None, (_uncertain(change),)

    findings: list[Finding] = []
    added = tuple(sorted(after.tables.keys() - before.tables.keys()))
    if connector == policy.connector and before.tables_known:
        for table in added:
            if table not in policy.allowed_tables:
                findings.append(
                    Finding(
                        "VIOLATION",
                        change.path,
                        after.tables[table],
                        "В область захвата добавлена таблица вне разрешённого списка.",
                        rule="CDC-01",
                        source=policy.source,
                        table=table,
                    )
                )
    if before.issue is not None or after.issue is not None:
        findings.append(_uncertain(change, after.issue))
        return None, tuple(findings)

    removed = tuple(sorted(before.tables.keys() - after.tables.keys()))
    delta = CaptureDelta(connector, added, removed, before.topic, after.topic)
    return delta, tuple(findings)
