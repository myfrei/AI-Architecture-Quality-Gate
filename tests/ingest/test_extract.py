import base64
import io
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    from PIL import Image, ImageChops

    from archguard.ingest import extract
except ModuleNotFoundError as exc:
    if exc.name not in {"pdfplumber", "pypdfium2", "PIL", "cv2", "numpy"}:
        raise
    raise unittest.SkipTest("Requires document extraction dependencies") from exc

FILES = Path(__file__).resolve().parents[2] / "examples/sources"


class ExtractionTests(unittest.TestCase):
    def test_signature_and_limits_are_checked_before_recognition(self) -> None:
        raw = (FILES / "adr-cdc.png").read_bytes()
        with patch.object(extract, "extract_rule") as recognize:
            for value in (b"", b"not an image", b"<?xml" + raw, raw[:10]):
                with self.subTest(size=len(value)), self.assertRaises((ValueError, OSError)):
                    extract.extract("adr-cdc", value)
            for limit in ("MAX_BYTES", "MAX_PIXELS"):
                with patch.object(extract, limit, 10), self.assertRaises(ValueError):
                    extract.extract("adr-cdc", raw)
            recognize.assert_not_called()
        with self.assertRaises(ValueError):
            extract.extract("connector-table", raw)
        with (
            patch.object(extract, "MAX_PAGES", 1),
            self.assertRaisesRegex(ValueError, "page count"),
        ):
            extract.extract("connector-table", (FILES / "connector-table.pdf").read_bytes())

    def test_second_table_row_omits_neighbor_but_retains_header(self) -> None:
        result = extract.extract("connector-table", (FILES / "connector-table.pdf").read_bytes())
        self.assertEqual(result["warnings"], [])
        first, second = result["candidates"]
        self.assertEqual(second["fact"]["page"], 2)
        self.assertIn("audit.events", second["fact"]["text"])
        self.assertNotIn("notification.status", second["fact"]["text"])
        top = second["fact"]["bbox"][1]
        height = second["fact"]["bbox"][3] - top
        with Image.open(io.BytesIO(base64.b64decode(second["crop"]))) as crop:
            first_cell = first["fact"]["cells"][2]
            y0 = round((first_cell[1] - top) / height * crop.height) + 2
            y1 = round((first_cell[3] - top) / height * crop.height) - 2
            self.assertLess(y0, y1)
            dark = ImageChops.invert(crop.convert("RGB"))
            self.assertIsNone(dark.crop((0, y0, crop.width, y1)).getbbox())
            self.assertIsNotNone(dark.crop((0, 0, crop.width, y0 - 2)).getbbox())
            self.assertIsNotNone(dark.crop((0, y1 + 4, crop.width, crop.height - 2)).getbbox())

    def test_missing_facts_remain_unresolved(self) -> None:
        with patch.object(
            extract, "extract_diagram", return_value=([], ["DIAGRAM_AMBIGUOUS_ARROW"])
        ):
            result = extract.extract("delivery-flow", (FILES / "delivery-flow.png").read_bytes())
        self.assertEqual(result["candidates"], [])
        self.assertEqual(result["warnings"], ["DIAGRAM_AMBIGUOUS_ARROW", "NO_FACTS"])
