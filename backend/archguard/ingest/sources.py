"""Extract reviewable rule clauses and table rows with page-relative evidence."""

import csv
import io
import re
import subprocess
from collections.abc import Sequence
from itertools import pairwise

from pdfplumber.page import Page
from PIL import Image

from .models import Box, Candidate

_HEADING = re.compile(r"(?:\d+[.)]\s*)?Правило\s+([A-ZА-Я]{2,12}-[0-9]{2,6})")
_CLAUSE = re.compile(
    r"Коннектор\s+([A-Za-z0-9_-]{1,128})\s+может\s+читать\s+только\s+"
    r"([A-Za-z_][A-Za-z_0-9]{0,62}\.[A-Za-z_][A-Za-z_0-9]{0,62})\.?"
)
_TOPIC = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,127}")
_CONSUMER = re.compile(r"[A-Za-z0-9_-]{1,128}")


def _envelope(boxes: Sequence[Box]) -> Box:
    return (
        min(b[0] for b in boxes),
        min(b[1] for b in boxes),
        max(b[2] for b in boxes),
        max(b[3] for b in boxes),
    )


def _tesseract(image: Image.Image, *options: str) -> str:
    data = io.BytesIO()
    image.convert("L").save(data, format="PPM")
    result = subprocess.run(
        ["tesseract", "stdin", "stdout", *options],
        input=data.getvalue(),
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=30,
        check=True,
    )
    return result.stdout.decode("utf-8")


def _ocr_lines(image: Image.Image) -> list[tuple[str, tuple[Box, ...]]]:
    tsv = _tesseract(image, "-l", "rus+eng", "--psm", "6", "tsv")
    lines: dict[tuple[str, str, str], list[tuple[str, Box]]] = {}
    reader = csv.DictReader(io.StringIO(tsv), delimiter="\t", quoting=csv.QUOTE_NONE)
    for row in reader:
        if None in row or None in row.values():
            raise ValueError("Malformed OCR output")
        if row["level"] != "5" or not row["text"].strip():
            continue
        x, y = int(row["left"]), int(row["top"])
        right, bottom = x + int(row["width"]), y + int(row["height"])
        if not (0 <= x < right <= image.width and 0 <= y < bottom <= image.height):
            raise ValueError("Invalid OCR box")
        box = (x / image.width, y / image.height, right / image.width, bottom / image.height)
        key = (row["block_num"], row["par_num"], row["line_num"])
        lines.setdefault(key, []).append((row["text"], box))
    return [
        (" ".join(word for word, _ in tokens), tuple(b for _, b in tokens))
        for tokens in lines.values()
    ]


def _identifier(image: Image.Image, box: Box) -> str:
    # Mixed-language OCR may confuse scripts and change the case of identifiers.
    x0, y0, x1, y1 = box
    w, h = image.size
    margin = max(2, round((y1 - y0) * h / 6))
    crop = image.crop(
        (
            max(0, round(x0 * w) - margin),
            max(0, round(y0 * h) - margin),
            min(w, round(x1 * w) + margin),
            min(h, round(y1 * h) + margin),
        )
    )
    return _tesseract(crop, "-l", "eng", "--psm", "7").strip()


def _read_rule(image: Image.Image, page: int) -> tuple[list[Candidate], list[str]]:
    matches = []
    for (heading, heading_words), (body, body_words) in pairwise(_ocr_lines(image)):
        title = _HEADING.fullmatch(heading)
        clause = _CLAUSE.fullmatch(body)
        if not title or not clause or len(body_words) != 6:
            continue
        title_box, text_box = _envelope(heading_words), _envelope(body_words)
        # A detached paragraph cannot be used to complete a different section's heading.
        height = max(title_box[3] - title_box[1], text_box[3] - text_box[1])
        if not 0 <= text_box[1] - title_box[3] <= 3 * height:
            continue
        matches.append((title, clause, heading_words, body_words))
    if len(matches) != 1:
        return [], ["RULE_AMBIGUOUS" if matches else "RULE_NOT_RECOGNIZED"]
    title, clause, heading_words, body_words = matches[0]
    rule = _identifier(image, heading_words[-1])
    connector = _identifier(image, body_words[1])
    table = _identifier(image, body_words[-1]).removesuffix(".")
    if (
        not re.fullmatch(r"[A-Z]{2,12}-[0-9]{2,6}", rule)
        or len(rule) != len(title[1])
        or any(a.isascii() and a != b for a, b in zip(title[1], rule, strict=True))
        or connector.lower() != clause[1].lower()
        or table.lower() != clause[2].lower()
    ):
        return [], ["RULE_NOT_RECOGNIZED"]
    text = f"{title[0][: title.start(1)]}{rule}\nКоннектор {connector} может читать только {table}."
    bbox = _envelope(heading_words + body_words)
    return [Candidate("APPLIES_TO", rule, connector, page, bbox, text, qualifier=table)], []


def extract_rule(image: Image.Image, page: int) -> tuple[list[Candidate], list[str]]:
    try:
        return _read_rule(image, page)
    except (OSError, subprocess.SubprocessError, KeyError, ValueError, csv.Error):
        return [], ["RULE_OCR_FAILED"]


def _cell_box(page: Page, cell: Box) -> Box:
    x0, top, x1, bottom = cell
    left, start, right, end = page.bbox
    if not (left <= x0 < x1 <= right and start <= top < bottom <= end):
        raise ValueError("Invalid table geometry")
    return (
        (x0 - left) / page.width,
        (top - start) / page.height,
        (x1 - left) / page.width,
        (bottom - start) / page.height,
    )


def extract_table(page_obj: Page, page: int) -> tuple[list[Candidate], list[str]]:
    found: list[Candidate] = []
    warnings: set[str] = set()
    for table in page_obj.find_tables():
        matrix = table.extract()
        rows = table.rows
        if not matrix or len(matrix) < 2:
            warnings.add("TABLE_INCOMPLETE")
            continue
        header = [(value or "").strip() for value in matrix[0]]
        if len(header) != 2 or set(header) != {"Топик", "Обработчик"}:
            warnings.add("TABLE_HEADER_UNKNOWN")
            continue
        for row, values in zip(rows[1:], matrix[1:], strict=True):
            cells = rows[0].cells + row.cells
            if len(values) != 2 or len(cells) != 4 or None in cells:
                warnings.add("TABLE_ROW_INCOMPLETE")
                continue
            topic = (values[header.index("Топик")] or "").strip()
            consumer = (values[header.index("Обработчик")] or "").strip()
            if not _TOPIC.fullmatch(topic) or not _CONSUMER.fullmatch(consumer):
                warnings.add("TABLE_ROW_INVALID")
                continue
            try:
                boxes = tuple(_cell_box(page_obj, c) for c in cells if c is not None)
            except ValueError:
                warnings.add("TABLE_GEOMETRY_INVALID")
                continue
            found.append(
                Candidate(
                    "CONSUMED_BY",
                    topic,
                    consumer,
                    page,
                    _envelope(boxes),
                    f"Топик {topic}\nОбработчик {consumer}",
                    boxes,
                )
            )
    return found, sorted(warnings)
