import shutil
import subprocess
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

try:
    import pdfplumber
    from PIL import Image
except ModuleNotFoundError as exc:
    if exc.name not in {"pdfplumber", "PIL"}:
        raise
    raise unittest.SkipTest("The document extractor requires pdfplumber and Pillow") from exc

from archguard.ingest import sources

SOURCES = Path(__file__).resolve().parents[2] / "examples/quiz" / "sources"


class RuleTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("tesseract"), "Requires Tesseract rus+eng")
    def test_scanned_rule(self) -> None:
        langs = subprocess.check_output(["tesseract", "--list-langs"], timeout=5, text=True)
        if not {"rus", "eng"}.issubset(langs.splitlines()):
            self.skipTest("Requires Tesseract rus+eng data")
        with Image.open(SOURCES / "adr-cdc.png") as image:
            found, warnings = sources.extract_rule(image.convert("RGB"), 1)
        self.assertEqual(warnings, [])
        (rule,) = found
        self.assertEqual(
            (rule.predicate, rule.subject, rule.object), ("APPLIES_TO", "CDC-01", "status")
        )
        self.assertEqual(rule.qualifier, "notification.outbox")
        self.assertEqual(rule.page, 1)
        self.assertIn("notification.outbox", rule.text)
        x0, top, x1, bottom = rule.bbox
        self.assertTrue(0.10 < x0 < 0.16 and 0.17 < top < 0.22)
        self.assertTrue(0.73 < x1 < 0.84 and 0.23 < bottom < 0.27)

    def test_dynamic_rule_with_tesseract_word_coordinates(self) -> None:
        tsv = (
            "level\tblock_num\tpar_num\tline_num\tleft\ttop\twidth\theight\ttext\n"
            "5\t1\t1\t1\t10\t30\t25\t10\tПравило\n"
            "5\t1\t1\t1\t42\t30\t18\t10\tETL-29\n"
            "5\t1\t1\t2\t10\t50\t15\t10\tКоннектор\n"
            "5\t1\t1\t2\t26\t50\t10\t10\tother\n"
            "5\t1\t1\t2\t37\t50\t10\t10\tможет\n"
            "5\t1\t1\t2\t48\t50\t10\t10\tчитать\n"
            "5\t1\t1\t2\t59\t50\t10\t10\tтолько\n"
            "5\t1\t1\t2\t70\t50\t20\t10\taudit.data.\n"
        )
        output = [Mock(stdout=s.encode()) for s in (tsv, "ETL-29", "other", "audit.data.")]
        with patch.object(subprocess, "run", side_effect=output):
            found, warnings = sources.extract_rule(Image.new("RGB", (100, 100)), 7)
        self.assertFalse(warnings)
        (rule,) = found
        self.assertEqual(
            (rule.subject, rule.object, rule.qualifier), ("ETL-29", "other", "audit.data")
        )
        self.assertEqual((rule.page, rule.bbox), (7, (0.1, 0.3, 0.9, 0.6)))
        for tokens in (
            ("XXX-29", "other", "audit.data."),
            ("ETL-29", "another", "audit.data."),
            ("ETL-29", "other", "audit.private."),
        ):
            with (
                self.subTest(tokens=tokens),
                patch.object(sources, "_tesseract", side_effect=[tsv, *tokens]),
            ):
                result = sources.extract_rule(Image.new("RGB", (100, 100)), 7)
            self.assertEqual(result, ([], ["RULE_NOT_RECOGNIZED"]))

    def test_ambiguous_or_untrusted_clauses_are_not_facts(self) -> None:
        title = ("4. Правило ETL-12", ((0.1, 0.1, 0.6, 0.2),))
        clause = ("Коннектор test может читать только a.b.", ((0.1, 0.25, 0.9, 0.35),) * 6)
        for lines in (
            [title, clause, title, clause],
            [title, (clause[0] + " private-marker", clause[1])],
            [title, ("Коннектор test не может читать только a.b.", clause[1])],
            [title, (clause[0], ((0.1, 0.85, 0.9, 0.95),) * 6)],
            [],
        ):
            with self.subTest(lines=lines), patch.object(sources, "_ocr_lines", return_value=lines):
                found, warnings = sources.extract_rule(Image.new("RGB", (100, 100)), 1)
            self.assertFalse(found)
            self.assertTrue(warnings)
            self.assertNotIn("private-marker", str(warnings))

    def test_timeout_does_not_produce_evidence(self) -> None:
        error = subprocess.TimeoutExpired("tesseract", 30, stderr=b"private-marker")
        with patch.object(subprocess, "run", side_effect=error):
            result = sources.extract_rule(Image.new("RGB", (100, 100)), 1)
        self.assertEqual(result, ([], ["RULE_OCR_FAILED"]))

    def test_incomplete_ocr_output_is_rejected(self) -> None:
        with patch.object(sources, "_tesseract", return_value="level\ttext\n5\n"):
            result = sources.extract_rule(Image.new("RGB", (100, 100)), 1)
        self.assertEqual(result, ([], ["RULE_OCR_FAILED"]))


class SubscriptionTests(unittest.TestCase):
    def test_real_pdf_has_row_and_header_coordinates(self) -> None:
        with pdfplumber.open(SOURCES / "connector-table.pdf") as pdf:
            self.assertEqual(sources.extract_table(pdf.pages[0], 1), ([], []))
            found, warnings = sources.extract_table(pdf.pages[1], 2)
        self.assertFalse(warnings)
        self.assertEqual(
            [(f.subject, f.object) for f in found],
            [("notification.status", "worker"), ("audit.events", "auditor")],
        )
        for i, fact in enumerate(found):
            self.assertEqual((fact.predicate, fact.page), ("CONSUMED_BY", 2))
            self.assertEqual(len(fact.cells), 4)
            self.assertEqual(fact.cells[0], (80 / 600, 242 / 800, 296 / 600, 278 / 800))
            self.assertEqual(fact.cells[3][1], (278 + i * 36) / 800)
            self.assertEqual(fact.bbox, (80 / 600, 242 / 800, 454 / 600, (314 + i * 36) / 800))
            self.assertIn("Топик", fact.text)
            self.assertIn("Обработчик", fact.text)
        self.assertNotIn("worker", found[1].text)

    def test_swapped_columns_and_incomplete_rows(self) -> None:
        page = Mock(width=100, height=100, bbox=(0, 0, 100, 100))
        table = Mock()
        page.find_tables.return_value = [table]
        table.rows = [
            Mock(cells=[(0, 0, 50, 20), (50, 0, 100, 20)]),
            Mock(cells=[(0, 20, 50, 40), (50, 20, 100, 40)]),
            Mock(cells=[None, (50, 40, 100, 60)]),
            Mock(cells=[(0, 60, 50, 80), (50, 60, 100, 80)]),
        ]
        table.extract.return_value = [
            ["Обработчик", "Топик"],
            ["dispatcher", "posts.changed"],
            [None, "posts.deleted"],
            ["private-marker with spaces", "foo.bar"],
        ]
        found, warnings = sources.extract_table(page, 4)
        self.assertEqual([(f.subject, f.object) for f in found], [("posts.changed", "dispatcher")])
        self.assertEqual(warnings, ["TABLE_ROW_INCOMPLETE", "TABLE_ROW_INVALID"])
        self.assertNotIn("private-marker", str(found + warnings))
        table.rows[1].cells[0] = (-1, 20, 50, 40)
        found, warnings = sources.extract_table(page, 4)
        self.assertFalse(found)
        self.assertIn("TABLE_GEOMETRY_INVALID", warnings)
        table.extract.return_value[0] = ["Топик", "Топик"]
        self.assertEqual(sources.extract_table(page, 4), ([], ["TABLE_HEADER_UNKNOWN"]))
