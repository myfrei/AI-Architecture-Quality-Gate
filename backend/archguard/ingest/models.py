import hashlib
import json
import math
import re
from dataclasses import dataclass
from typing import TypeAlias

from .config import MAX_PAGES, SOURCES
from .guard import check_text

Box: TypeAlias = tuple[float, float, float, float]


def digest(value: object) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(payload.encode("ascii")).hexdigest()


def valid_box(box: Box) -> bool:
    return (
        len(box) == 4
        and all(type(v) in (float, int) and math.isfinite(v) for v in box)
        and 0 <= box[0] < box[2] <= 1
        and 0 <= box[1] < box[3] <= 1
    )


@dataclass(frozen=True, slots=True)
class Candidate:
    predicate: str
    subject: str
    object: str
    page: int
    bbox: Box
    text: str
    cells: tuple[Box, ...] = ()
    qualifier: str | None = None

    def __post_init__(self) -> None:
        if (
            self.predicate not in {pred for _, pred in SOURCES.values()}
            or not all(
                re.fullmatch(r"[a-zA-Z0-9_.-]{1,128}", s) for s in (self.subject, self.object)
            )
            or type(self.page) is not int
            or not 1 <= self.page <= MAX_PAGES
            or not valid_box(self.bbox)
            or not 1 <= len(self.text) <= 1024
            or "\x00" in self.text
            or not self.text.strip()
            or len(self.cells) > 4
        ):
            raise ValueError("Invalid candidate")
        for cell in self.cells:
            if not valid_box(cell) or not (
                self.bbox[0] <= cell[0] < cell[2] <= self.bbox[2]
                and self.bbox[1] <= cell[1] < cell[3] <= self.bbox[3]
            ):
                raise ValueError("Cell outside evidence")
        if self.predicate == "APPLIES_TO" and self.subject != "WS-01":
            if not self.qualifier or not re.fullmatch(
                r"[A-Za-z_]\w*\.[A-Za-z_]\w*", self.qualifier, re.ASCII
            ):
                raise ValueError("Invalid rule table")
        elif self.qualifier is not None:
            raise ValueError("Unexpected qualifier")
        # The registrar and publisher deserialize candidates from outside their trust boundary.
        check_text("\n".join((self.subject, self.object, self.qualifier or "", self.text)))


@dataclass(frozen=True, slots=True)
class Record:
    chunk_id: str
    assertion_id: str
    document_id: str
    candidate: Candidate
    vector: list[float]
