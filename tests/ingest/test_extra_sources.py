import base64
import io
import shutil
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    import pdfplumber
    from PIL import Image, ImageChops

    from archguard.ingest import extra_sources
    from archguard.ingest.extract import extract
except ModuleNotFoundError as exc:
    if exc.name not in {"pdfplumber", "pypdfium2", "PIL", "cv2", "numpy"}:
        raise
    raise unittest.SkipTest("Requires document extraction dependencies") from exc

FILES = Path(__file__).resolve().parents[2] / "examples/quiz/sources"


class OwnershipTests(unittest.TestCase):
    def test_rule_and_selected_row_are_visible_without_other_owners(self) -> None:
        result = extract("ownership", (FILES / "ownership.pdf").read_bytes())
        self.assertEqual(result["warnings"], [])
        rows = result["candidates"]
        self.assertEqual(
            [(r["fact"]["subject"], r["fact"]["predicate"], r["fact"]["object"]) for r in rows],
            [
                ("notification", "OWNS", "notification.outbox"),
                ("notification", "OWNS", "notification.delivery"),
                ("quiz", "OWNS", "quiz.attempt"),
                ("audit", "OWNS", "audit.record"),
            ],
        )
        fact = rows[-1]["fact"]
        self.assertEqual(fact["page"], 1)
        self.assertIn("DB-01", fact["text"])
        self.assertNotIn("quiz.attempt", fact["text"])
        self.assertEqual(len(fact["cells"]), 4)
        top, bottom = fact["bbox"][1], fact["bbox"][3]
        with Image.open(io.BytesIO(base64.b64decode(rows[-1]["crop"]))) as crop:
            scale = crop.height / (bottom - top)
            first = round((fact["cells"][0][1] - top) * scale)
            hidden_start = round((fact["cells"][0][3] - top) * scale)
            hidden_end = round((fact["cells"][2][1] - top) * scale)
            ink = ImageChops.invert(crop.convert("RGB"))
            self.assertIsNotNone(ink.crop((0, 0, crop.width, first - 2)).getbbox())
            self.assertIsNone(ink.crop((0, hidden_start + 2, crop.width, hidden_end - 2)).getbbox())
            self.assertIsNotNone(
                ink.crop((4, hidden_end + 4, crop.width - 4, crop.height - 4)).getbbox()
            )

    def test_ownership_comes_from_column_headers(self) -> None:
        with pdfplumber.open(FILES / "ownership.pdf") as pdf:
            page = pdf.pages[0]
            table = page.find_tables()[0]
            swapped = [row[::-1] for row in table.extract()]
            swapped[1] = ["delivery", "case.delivery"]
            with (
                patch.object(page, "find_tables", return_value=[table]),
                patch.object(table, "extract", return_value=swapped),
            ):
                facts, warnings = extra_sources.extract_ownership(page, 4)
            self.assertEqual(warnings, [])
            self.assertEqual(
                (facts[0].subject, facts[0].object, facts[0].page), ("delivery", "case.delivery", 4)
            )

    def test_missing_clause_or_duplicate_table_invalidates_whole_register(self) -> None:
        with pdfplumber.open(FILES / "ownership.pdf") as pdf:
            page = pdf.pages[0]
            with patch.object(page, "extract_text_lines", return_value=[]):
                self.assertEqual(
                    extra_sources.extract_ownership(page, 1), ([], ["OWNERSHIP_RULE_INVALID"])
                )
            table = page.find_tables()[0]
            for bad_row in (
                ["quiz.attempt", "other"],
                ["quiz.attempt;", "other"],
                ["test", "quiz"],
                ["db.foo", "bad owner"],
            ):
                matrix = table.extract()
                matrix[-1][:] = bad_row
                with (
                    self.subTest(row=bad_row),
                    patch.object(page, "find_tables", return_value=[table]),
                    patch.object(table, "extract", return_value=matrix),
                ):
                    facts, warnings = extra_sources.extract_ownership(page, 1)
                self.assertEqual(facts, [])
                self.assertTrue(warnings)


class SocketTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("tesseract"), "Requires Tesseract rus+eng")
    def test_real_scan_is_bound_to_clause_and_excludes_private_footer(self) -> None:
        langs = subprocess.check_output(["tesseract", "--list-langs"], timeout=5, text=True)
        if not {"rus", "eng"}.issubset(langs.splitlines()):
            self.skipTest("Requires Tesseract rus+eng data")
        result = extract("sockets", (FILES / "sockets.png").read_bytes())
        self.assertEqual(result["warnings"], [])
        (row,) = result["candidates"]
        fact = row["fact"]
        self.assertEqual(
            (fact["subject"], fact["predicate"], fact["object"]), ("WS-01", "APPLIES_TO", "gateway")
        )
        self.assertIsNone(fact["qualifier"])
        self.assertIn("WebSocket", fact["text"])
        self.assertNotIn("QUARTZ", fact["text"])
        self.assertLess(fact["bbox"][3], 0.3)

    def test_ambiguous_misread_and_unrelated_ocr_results_are_not_facts(self) -> None:
        heading = ("1. Правило WS-01", ((0.1, 0.1, 0.4, 0.15),) * 3)
        clause = (
            "Клиентские подключения WebSocket принимает только ingress.",
            ((0.1, 0.16, 0.9, 0.2),) * 6,
        )
        image = Image.new("RGB", (100, 100))
        with patch.object(extra_sources, "_ocr_lines", return_value=[heading, clause]):
            with patch.object(extra_sources, "_identifier", side_effect=["WS-01", "ingress."]):
                facts, warnings = extra_sources.extract_sockets(image, 3)
                self.assertEqual(warnings, [])
                self.assertEqual((facts[0].object, facts[0].page), ("ingress", 3))
            with patch.object(extra_sources, "_identifier", side_effect=["WS-01", "different."]):
                self.assertEqual(
                    extra_sources.extract_sockets(image, 3), ([], ["SOCKETS_RULE_INVALID"])
                )
        for lines in (
            [heading, clause, heading, clause],
            [heading, (clause[0].replace("только", "не только"), clause[1])],
            [heading, (clause[0], ((0.1, 0.7, 0.9, 0.8),) * 6)],
            [clause],
        ):
            with (
                self.subTest(lines=lines),
                patch.object(extra_sources, "_ocr_lines", return_value=lines),
            ):
                facts, warnings = extra_sources.extract_sockets(image, 1)
                self.assertEqual(facts, [])
                self.assertTrue(warnings)
