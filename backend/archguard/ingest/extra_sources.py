"""Read the ownership register and the WebSocket policy from the supported templates."""

import csv
import re
import subprocess

from pdfplumber.page import Page
from PIL import Image

from .models import Box, Candidate
from .sources import _cell_box, _envelope, _identifier, _ocr_lines

_DB_TITLE = "1. Правило DB-01"
_DB_CLAUSE = "Изменять таблицу может только её владелец."
_SERVICE = re.compile(r"[a-z][a-z0-9_-]{0,62}")
_TABLE = re.compile(r"[a-z_][a-z0-9_]{0,62}\.[a-z_][a-z0-9_]{0,62}")
_WS_TITLE = "1. Правило WS-01"
_WS_CLAUSE = re.compile(
    r"Клиентские подключения WebSocket принимает только ([a-z][a-z0-9_-]{0,62})\."
)


def _adjacent(first: Box, second: Box) -> bool:
    line_height = max(first[3] - first[1], second[3] - second[1])
    return (
        0 <= second[1] - first[3] <= 3 * line_height
        and first[0] < second[2]
        and second[0] < first[2]
    )


def _ownership_rule(page: Page, table_top: float) -> Box | None:
    lines = page.extract_text_lines(return_chars=False)
    above = [line for line in lines if line["bottom"] <= table_top]
    if len(above) < 2 or sum("DB-01" in line["text"] for line in lines) != 1:
        return None
    heading, clause = above[-2:]
    if heading["text"] != _DB_TITLE or clause["text"] != _DB_CLAUSE:
        return None
    title, body = (
        _cell_box(page, (line["x0"], line["top"], line["x1"], line["bottom"]))
        for line in (heading, clause)
    )
    if not _adjacent(title, body) or table_top - clause["bottom"] > 3 * (
        clause["bottom"] - clause["top"]
    ):
        return None
    return _envelope((title, body))


def extract_ownership(page_obj: Page, page: int) -> tuple[list[Candidate], list[str]]:
    """Every ownership citation includes the rule, the two headers and one data row."""
    tables = page_obj.find_tables()
    if len(tables) != 1:
        return [], ["OWNERSHIP_TABLE_MISSING" if not tables else "OWNERSHIP_TABLE_AMBIGUOUS"]
    table = tables[0]
    rule = _ownership_rule(page_obj, table.bbox[1])
    if rule is None:
        return [], ["OWNERSHIP_RULE_INVALID"]
    matrix = table.extract()
    rows = table.rows
    if len(matrix) < 2 or len(matrix) != len(rows):
        return [], ["OWNERSHIP_TABLE_INCOMPLETE"]
    header = [(value or "").strip() for value in matrix[0]]
    if len(header) != 2 or set(header) != {"Таблица", "Владелец"}:
        return [], ["OWNERSHIP_HEADER_INVALID"]
    facts = []
    seen: set[str] = set()
    for row, values in zip(rows[1:], matrix[1:], strict=True):
        cells = rows[0].cells + row.cells
        if len(values) != 2 or len(cells) != 4 or None in cells:
            return [], ["OWNERSHIP_ROW_INCOMPLETE"]
        name = (values[header.index("Таблица")] or "").strip()
        owner = (values[header.index("Владелец")] or "").strip()
        if not _TABLE.fullmatch(name) or not _SERVICE.fullmatch(owner):
            return [], ["OWNERSHIP_ROW_INVALID"]
        if name in seen:
            return [], ["OWNERSHIP_AMBIGUOUS"]
        seen.add(name)
        boxes = tuple(_cell_box(page_obj, cell) for cell in cells if cell is not None)
        facts.append(
            Candidate(
                "OWNS",
                owner,
                name,
                page,
                _envelope((rule, *boxes)),
                f"{_DB_TITLE}\n{_DB_CLAUSE}\nТаблица {name}\nВладелец {owner}",
                boxes,
            )
        )
    return facts, []


def extract_sockets(image: Image.Image, page: int) -> tuple[list[Candidate], list[str]]:
    """The rule clause is authoritative. Labels in the illustration are not ACLs."""
    try:
        lines = _ocr_lines(image)
        positions = [i for i, (text, _) in enumerate(lines) if "WS-01" in text]
        if len(positions) != 1 or positions[0] + 1 >= len(lines):
            return [], ["SOCKETS_RULE_AMBIGUOUS" if len(positions) > 1 else "SOCKETS_RULE_MISSING"]
        index = positions[0]
        title, heading_words = lines[index]
        body, words = lines[index + 1]
        clause = _WS_CLAUSE.fullmatch(body)
        if title != _WS_TITLE or not clause or len(heading_words) != 3 or len(words) != 6:
            return [], ["SOCKETS_RULE_INVALID"]
        first, second = _envelope(heading_words), _envelope(words)
        if not _adjacent(first, second):
            return [], ["SOCKETS_RULE_INVALID"]
        code = _identifier(image, heading_words[-1])
        service = _identifier(image, words[-1]).removesuffix(".")
        if code != "WS-01" or service != clause[1]:
            return [], ["SOCKETS_RULE_INVALID"]
        fact = Candidate(
            "APPLIES_TO", code, service, page, _envelope((first, second)), f"{title}\n{body}"
        )
        return [fact], []
    except (OSError, subprocess.SubprocessError, KeyError, ValueError, csv.Error):
        return [], ["SOCKETS_OCR_FAILED"]
