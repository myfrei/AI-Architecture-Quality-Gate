"""Read labelled horizontal arrows between pairs of rectangular nodes."""

import re
import subprocess
from dataclasses import dataclass
from typing import TypeAlias

import cv2
import numpy as np
from numpy.typing import NDArray
from PIL import Image

from .models import Box, Candidate

_Mask: TypeAlias = NDArray[np.uint8]
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*(?:\.[A-Za-z_][A-Za-z0-9_-]*)*")
_MAX_ROWS = 12


@dataclass(frozen=True, slots=True)
class _Rect:
    x1: int
    y1: int
    x2: int
    y2: int

    @property
    def height(self) -> int:
        return self.y2 - self.y1

    def inside(self) -> "_Rect":
        pad = max(2, self.height // 24)
        return _Rect(self.x1 + pad, self.y1 + pad, self.x2 - pad, self.y2 - pad)

    def coordinates(self, mask: _Mask) -> Box:
        height, width = mask.shape
        return self.x1 / width, self.y1 / height, self.x2 / width, self.y2 / height


def _nodes(mask: _Mask) -> list[_Rect]:
    # The holes inside node borders stay separate even when the shaft touches both nodes.
    contours, hierarchy = cv2.findContours(mask, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
    if hierarchy is None:
        return []
    height, width = mask.shape
    boxes: list[_Rect] = []
    for index, contour in enumerate(contours):
        if hierarchy[0, index, 3] < 0:
            continue
        x, y, w, h = cv2.boundingRect(contour)
        if w < max(32, width // 18) or h < max(24, height // 28):
            continue
        if w < h or cv2.contourArea(contour) < 0.94 * (w - 1) * (h - 1):
            continue
        boxes.append(_Rect(x, y, x + w, y + h))
        if len(boxes) > 2 * _MAX_ROWS:
            return []
    return sorted(boxes, key=lambda box: box.y1)


def _arrow(mask: _Mask, region: _Rect) -> tuple[bool, int] | None:
    """Return left-to-right and the top of the shaft component, only for one clear tip."""
    gap = mask[region.y1 : region.y2, region.x1 : region.x2]
    width = gap.shape[1]
    if width < 24:
        return None
    _, components, stats, _ = cv2.connectedComponentsWithStats(gap)
    margin = max(2, width // 40)
    spanning = [
        i
        for i in range(1, len(stats))
        if stats[i, cv2.CC_STAT_LEFT] <= margin
        and stats[i, cv2.CC_STAT_LEFT] + stats[i, cv2.CC_STAT_WIDTH] >= width - margin
    ]
    if len(spanning) != 1:
        return None
    component = spanning[0]
    x, y, w, h, _ = map(int, stats[component])
    line = components[y : y + h, x : x + w] == component
    top = line.argmax(axis=0)
    bottom = h - line[::-1].argmax(axis=0)
    heights = bottom - top
    shaft = float(np.median(heights[w // 3 : 2 * w // 3]))
    axis = (top + bottom) / 2
    if np.max(np.abs(axis - np.median(axis))) > max(2, shaft / 3):
        return None
    if not line[int(np.median(axis)), 1:-1].all():
        return None

    # A single head has a broad base at the shaft and tapers toward just one endpoint.
    tall = np.flatnonzero(heights > shaft * 1.5)
    if tall.size < 3 or np.any(np.diff(tall) != 1) or h < 2 * shaft:
        return None
    if tall[0] > w * 0.65:
        right = True
    elif tall[-1] < w * 0.35:
        right = False
        heights = heights[::-1]
    else:
        return None
    peak = int(heights.argmax())
    taper = heights[peak:]
    if len(taper) < 4 or taper[-1] > h * 0.6 or np.any(np.diff(taper) > 2):
        return None
    if not 0.25 * h <= len(taper) <= 3 * h:
        return None
    return right, region.y1 + y


def _label(mask: _Mask, rect: _Rect) -> tuple[str, Box] | None:
    pixels = mask[rect.y1 : rect.y2, rect.x1 : rect.x2]
    if not pixels.size:
        return None
    x, y, w, h = cv2.boundingRect(pixels)
    if h < 8 or w < max(4, h / 8) or w > 96 * h:
        return None
    bounds = _Rect(rect.x1 + x, rect.y1 + y, rect.x1 + x + w, rect.y1 + y + h)
    text = cv2.resize(255 - pixels[y : y + h, x : x + w], (round(w * 44 / h), 44))
    padded = cv2.copyMakeBorder(text, 12, 12, 12, 12, cv2.BORDER_CONSTANT, value=255)
    encoded = cv2.imencode(".png", padded)[1]
    result = subprocess.run(
        ["tesseract", "stdin", "stdout", "-l", "eng", "--psm", "7"],
        input=encoded.tobytes(),
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=5,
        check=True,
    )
    # Tesseract sometimes treats the dot separating schema and table as a word boundary.
    name = re.sub(r"[ \t]*\.[ \t]*", ".", result.stdout.decode("utf-8").strip())
    if not _NAME.fullmatch(name) or len(name) > 128:
        return None
    return name, bounds.coordinates(mask)


def extract_diagram(image: Image.Image, page: int) -> tuple[list[Candidate], list[str]]:
    gray = np.asarray(image.convert("L"), dtype=np.uint8)
    _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
    mask = np.asarray(binary, dtype=np.uint8)
    nodes = _nodes(mask)
    if not nodes:
        return [], ["DIAGRAM_NO_PAIRS"]
    candidates: list[Candidate] = []
    warnings: list[str] = []
    while nodes:
        row = [box for box in nodes if box.y1 < nodes[0].y2]
        nodes = nodes[len(row) :]
        if len(row) != 2:
            warnings.append("DIAGRAM_AMBIGUOUS_ROW")
            continue
        left, right = sorted(row, key=lambda box: box.x1)
        top, bottom = max(left.y1, right.y1), min(left.y2, right.y2)
        pad = max(2, (bottom - top) // 60)
        if bottom - top < 0.7 * max(left.height, right.height) or right.x1 - left.x2 < 2 * pad:
            warnings.append("DIAGRAM_AMBIGUOUS_ROW")
            continue
        gap = _Rect(left.x2 + pad, top, right.x1 - pad, bottom)
        arrow = _arrow(mask, gap)
        if arrow is None:
            warnings.append("DIAGRAM_AMBIGUOUS_ARROW")
            continue
        forward, limit = arrow
        predicate = _label(mask, _Rect(gap.x1, top, gap.x2, limit))
        source = _label(mask, (left if forward else right).inside())
        target = _label(mask, (right if forward else left).inside())
        if not predicate or predicate[0] != "WRITES" or not source or not target:
            warnings.append("DIAGRAM_UNREADABLE_LABEL")
            continue
        region = _Rect(left.x1, min(left.y1, right.y1), right.x2, max(left.y2, right.y2))
        candidates.append(
            Candidate(
                predicate="WRITES",
                subject=source[0],
                object=target[0],
                page=page,
                bbox=region.coordinates(mask),
                text=f"{source[0]} WRITES {target[0]}",
                cells=(source[1], target[1]),
            )
        )
    return candidates, warnings
