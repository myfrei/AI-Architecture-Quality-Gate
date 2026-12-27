"""Evaluate mapped service changes against approved ownership and gateway facts."""

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass

from archguard.json_input import STRICT_JSON
from archguard.policy.models import FileChange, Finding

_SERVICE = re.compile(r"[A-Za-z0-9_-]{1,128}")
_IDENT = r"[a-z_][a-z0-9_]{0,62}"
# V1 stays unchanged. V2 admits one literal equality, never a subquery or an expression.
_LITERAL = r"(?:true|false|[+-]?[0-9]+(?:\.[0-9]+)?|'(?:[^'$\\{}\r\n]|'')*')"
_UPDATE = rf"\s*UPDATE\s+(?P<table>{_IDENT}\.{_IDENT})\s+SET\s+{_IDENT}\s*=\s*(?:null|{_LITERAL})"
_WHERE = rf"(?:\s+WHERE\s+{_IDENT}\s*=\s*{_LITERAL})?"
_END = r"\s*;?\s*"
_UPDATES = {
    "sql.update.v1": re.compile(_UPDATE + _END, re.ASCII | re.IGNORECASE),
    "sql.update.v2": re.compile(_UPDATE + _WHERE + _END, re.ASCII | re.IGNORECASE),
}
_ENDPOINT = re.compile(r"/(?:[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*/?)?")
_TOKEN = re.compile(r"[^ \t\r\n]")
_REVIEW = "Для этого типа изменения требуется ревью архитектора"


@dataclass(frozen=True, slots=True)
class ServiceCheck:
    findings: tuple[Finding, ...]
    owner_tables: tuple[str, ...] = ()
    uses_socket_rule: bool = False


def _uncertain(change: FileChange, reason: str, line: int | None = None) -> Finding:
    return Finding("UNCERTAIN", change.path, change.target_line(line), reason)


def _database(
    change: FileChange, actor: str, owners: Mapping[str, tuple[str, ...]], parser: str
) -> ServiceCheck:
    pattern = _UPDATES.get(parser)
    if pattern is None:
        return ServiceCheck((_uncertain(change, _REVIEW),))
    before = pattern.fullmatch(change.before)
    after = pattern.fullmatch(change.after)
    if not before or not after:
        return ServiceCheck(
            (
                _uncertain(
                    change, "Ожидается один UPDATE schema.table с простым SET в обеих версиях."
                ),
            )
        )

    # Unquoted SQL identifiers are case insensitive in the supported grammar.
    table = after["table"].lower()
    line = 1 + change.after.count("\n", 0, after.start("table"))
    assigned = owners.get(table, ())
    if len(assigned) != 1 or not _SERVICE.fullmatch(assigned[0]):
        return ServiceCheck(
            (_uncertain(change, "Для таблицы не подтверждён единственный владелец.", line),)
        )

    if table == before["table"].lower() or actor == assigned[0]:
        return ServiceCheck((), (table,))
    violation = Finding(
        "VIOLATION",
        change.path,
        line,
        f"Сервис {actor} начинает изменять таблицу {table}, владельцем которой является {assigned[0]}.",
        rule="DB-01",
        table=table,
    )
    return ServiceCheck((violation,), (table,))


def is_endpoint(value: object) -> bool:
    return isinstance(value, str) and len(value) <= 256 and bool(_ENDPOINT.fullmatch(value))


def _routes(text: str) -> tuple[dict[str, int], int | None]:
    data = STRICT_JSON.decode(text)
    if not isinstance(data, dict) or data.keys() != {"websocket"}:
        raise ValueError("Unsupported route configuration")
    _, key_end = STRICT_JSON.raw_decode(text, text.index('"'))
    value = _TOKEN.search(text, text.index(":", key_end) + 1)
    if not value:
        raise ValueError("Missing route value")
    cursor = value.start()
    line = 1 + text.count("\n", 0, cursor)
    if not isinstance(data["websocket"], list):
        return {}, line

    # Walk validated JSON tokens to keep source lines even for escaped paths and keys.
    routes: dict[str, int] = {}
    issue = None
    for route in data["websocket"]:
        start = _TOKEN.search(text, cursor + 1)
        if not start:
            raise ValueError("Missing endpoint")
        line += text.count("\n", cursor, start.start())
        _, end = STRICT_JSON.raw_decode(text, start.start())
        if is_endpoint(route):
            routes.setdefault(route, line)
        elif issue is None:
            issue = line
        separator = _TOKEN.search(text, end)
        if not separator:
            raise ValueError("Missing separator")
        line += text.count("\n", start.start(), separator.start())
        cursor = separator.start()
    return routes, issue


def _sockets(change: FileChange, actor: str, gateway: str | None) -> ServiceCheck:
    if not gateway or not _SERVICE.fullmatch(gateway):
        return ServiceCheck((_uncertain(change, "Не подтверждено правило клиентских маршрутов."),))

    invalid = "В обеих версиях нужен массив websocket с явными путями клиентских маршрутов."
    try:
        before, base_issue = _routes(change.before)
        if base_issue is not None:
            return ServiceCheck((_uncertain(change, invalid),))
    except (ValueError, RecursionError):
        return ServiceCheck((_uncertain(change, invalid),))
    try:
        after, issue = _routes(change.after)
    except json.JSONDecodeError as error:
        return ServiceCheck((_uncertain(change, invalid, error.lineno),))
    except (ValueError, RecursionError):
        return ServiceCheck((_uncertain(change, invalid),))

    findings = []
    if actor != gateway:
        for route, line in after.items():
            if route not in before:
                findings.append(
                    Finding(
                        "VIOLATION",
                        change.path,
                        line,
                        f"Сервис {actor} добавляет клиентский маршрут {route} вне шлюза {gateway}.",
                        rule="WS-01",
                        route=route,
                    )
                )
    if issue is not None:
        findings.append(_uncertain(change, invalid, issue))
    return ServiceCheck(tuple(findings), uses_socket_rule=issue is None or bool(after))


def analyze_service(
    change: FileChange,
    *,
    binding: tuple[str, str] | None,
    owners: Mapping[str, tuple[str, ...]],
    gateway: str | None,
    visible: bool,
    parser: str = "sql.update.v1",
) -> ServiceCheck:
    if not binding or not visible:
        return ServiceCheck((_uncertain(change, _REVIEW),))
    code, actor = binding
    if not _SERVICE.fullmatch(actor):
        return ServiceCheck((_uncertain(change, "Для файла не подтверждён сервис."),))
    if code == "DB-01":
        return _database(change, actor, owners, parser)
    if code == "WS-01":
        return _sockets(change, actor, gateway)
    return ServiceCheck((_uncertain(change, _REVIEW),))
