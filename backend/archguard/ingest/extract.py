"""Document decoding runs only in the isolated, credential-free worker."""

import base64
import hashlib
import io
import math
from dataclasses import asdict
from typing import Any

import pdfplumber
import pypdfium2 as pdfium
from PIL import Image, ImageOps

from .config import MAX_BYTES, MAX_FACTS, MAX_PAGES, MAX_PIXELS, SOURCES
from .diagram import extract_diagram
from .extra_sources import extract_ownership, extract_sockets
from .guard import check_text
from .models import Box, Candidate
from .sources import _ocr_lines, extract_rule, extract_table


def _bounded(width: int, height: int) -> None:
    if min(width, height) < 1 or width * height > MAX_PIXELS:
        raise ValueError("Invalid page dimensions")


def _pixels(image: Image.Image, box: Box) -> tuple[int, int, int, int]:
    return (
        math.floor(box[0] * image.width),
        math.floor(box[1] * image.height),
        math.ceil(box[2] * image.width),
        math.ceil(box[3] * image.height),
    )


def evidence(image: Image.Image, fact: Candidate) -> bytes:
    region = _pixels(image, fact.bbox)
    if fact.predicate in {"CONSUMED_BY", "OWNS"}:
        if len(fact.cells) != 4:
            raise ValueError("Unbounded table row")
        crop = Image.new("RGB", (region[2] - region[0], region[3] - region[1]), "white")
        if fact.predicate == "OWNS":
            # Keep the rule above the header without revealing adjacent ownership rows.
            bottom = math.ceil(fact.cells[0][1] * image.height)
            crop.paste(image.crop((region[0], region[1], region[2], bottom)), (0, 0))
        for cell in fact.cells:
            coords = _pixels(image, cell)
            crop.paste(image.crop(coords), (coords[0] - region[0], coords[1] - region[1]))
    else:
        crop = image.crop(region)
    data = io.BytesIO()
    crop.save(data, format="PNG")
    return data.getvalue()


def extract(key: str, raw: bytes) -> dict[str, Any]:
    if key not in SOURCES or not 0 < len(raw) <= MAX_BYTES:
        raise ValueError("Invalid source")
    rows: list[dict[str, Any]] = []
    issues: set[str] = set()
    budget = MAX_BYTES

    def collect(image: Image.Image, page: int, table: pdfplumber.page.Page | None = None) -> None:
        nonlocal budget
        if key in {"connector-table", "ownership"}:
            if table is None:
                raise ValueError("Expected text PDF for the registry")
            reader = extract_ownership if key == "ownership" else extract_table
            candidates, warnings = reader(table, page)
        elif key == "sockets":
            candidates, warnings = extract_sockets(image, page)
        elif key == "adr-cdc":
            candidates, warnings = extract_rule(image, page)
        else:
            candidates, warnings = extract_diagram(image, page)
        issues.update(warnings)
        if len(rows) + len(candidates) > MAX_FACTS:
            raise ValueError("Too many facts")
        for candidate in candidates:
            crop = evidence(image, candidate)
            budget -= len(crop)
            if budget < 0:
                raise ValueError("Evidence limit exceeded")
            rows.append({"fact": asdict(candidate), "crop": base64.b64encode(crop).decode("ascii")})

    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        with Image.open(io.BytesIO(raw), formats=["PNG"]) as source:
            _bounded(*source.size)
            if getattr(source, "n_frames", 1) != 1:
                raise ValueError("Animated PNG unsupported")
            source.verify()
        with Image.open(io.BytesIO(raw), formats=["PNG"]) as source:
            collect(ImageOps.exif_transpose(source).convert("RGB"), 1)
    elif raw.startswith(b"%PDF-"):
        with pdfium.PdfDocument(raw) as pdf:
            if not 1 <= len(pdf) <= MAX_PAGES:
                raise ValueError("Invalid page count")
            with pdfplumber.open(io.BytesIO(raw)) as layout:
                if len(layout.pages) != len(pdf):
                    raise ValueError("Inconsistent page count")
                for index, page in enumerate(layout.pages):
                    surface = pdf[index]
                    try:
                        width, height = surface.get_size()
                        if abs(width - page.width) > 0.1 or abs(height - page.height) > 0.1:
                            raise ValueError("Unaligned PDF coordinates")
                        scale = 2 if key in {"connector-table", "ownership"} else 3
                        _bounded(math.ceil(width * scale), math.ceil(height * scale))
                        # Scan the entire page, including footers and pages without tables.
                        # A rejected page aborts the whole decoder job before any IPC result.
                        if len(page.chars) > 65_536:
                            raise ValueError("PDF text limit exceeded")
                        check_text(page.extract_text())
                        bitmap = surface.render(scale=scale, draw_annots=False)
                        try:
                            image = bitmap.to_pil().convert("RGB")
                            _bounded(*image.size)
                            if page.images:
                                check_text("\n".join(line for line, _ in _ocr_lines(image)))
                            collect(image, index + 1, page)
                        finally:
                            bitmap.close()
                    finally:
                        surface.close()
                        page.close()
    else:
        raise ValueError("Unsupported file signature")

    if not rows:
        issues.add("NO_FACTS")
    return {
        "sha256": hashlib.sha256(raw).hexdigest(),
        "candidates": rows,
        "warnings": sorted(issues),
    }
