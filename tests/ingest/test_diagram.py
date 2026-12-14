import shutil
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    import cv2
    import numpy as np
    from PIL import Image, ImageDraw

    from archguard.ingest import diagram
except ModuleNotFoundError as exc:
    if exc.name not in {"cv2", "numpy", "PIL"}:
        raise
    raise unittest.SkipTest("Requires diagram extraction dependencies") from exc

SOURCE = Path(__file__).resolve().parents[2] / "examples/quiz/sources/delivery-flow.png"


def _drawing(*, left: bool = False, right: bool = True, broken: bool = False) -> Image.Image:
    image = Image.new("RGB", (850, 200), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((30, 40, 260, 145), outline="black", width=3)
    draw.rectangle((600, 40, 800, 145), outline="black", width=3)
    draw.line((260, 100, 600, 100), fill="black", width=5)
    if right:
        draw.polygon(((570, 84), (570, 116), (600, 100)), fill="black")
    if left:
        draw.polygon(((290, 84), (290, 116), (260, 100)), fill="black")
    if broken:
        draw.rectangle((425, 95, 427, 105), fill="white")
    pixels = np.array(image)
    for label, x, y in (("alpha", 85, 102), ("data.row", 620, 102), ("WRITES", 374, 79)):
        cv2.putText(pixels, label, (x, y), cv2.FONT_HERSHEY_SIMPLEX, 1, (0, 0, 0), 2, cv2.LINE_AA)
    return Image.fromarray(pixels)


class DiagramTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("tesseract"), "Requires Tesseract with eng language data")
    def test_extract_real_labels_and_evidence(self) -> None:
        with Image.open(SOURCE) as image:
            candidates, warnings = diagram.extract_diagram(image.convert("RGB"), 1)
        self.assertEqual(warnings, [])
        self.assertEqual(
            [(c.subject, c.predicate, c.object) for c in candidates],
            [
                ("worker", "WRITES", "notification.delivery"),
                ("auditor", "WRITES", "audit.record"),
            ],
        )
        self.assertLess(candidates[0].bbox[3], candidates[1].bbox[1])
        for item in candidates:
            self.assertEqual(item.page, 1)
            x1, y1, x2, y2 = item.bbox
            self.assertTrue(0 <= x1 < x2 <= 1 and 0 <= y1 < y2 <= 1)
            subject, target = item.cells
            self.assertLess(subject[2], target[0])
            for left, top, right, bottom in item.cells:
                self.assertTrue(x1 < left < right < x2 and y1 < top < bottom < y2)

    @unittest.skipUnless(shutil.which("tesseract"), "Requires Tesseract with eng language data")
    def test_reversing_only_tip_swaps_nodes_and_label_boxes(self) -> None:
        forward, warnings = diagram.extract_diagram(_drawing(), 4)
        self.assertEqual(warnings, [])
        reverse, warnings = diagram.extract_diagram(_drawing(left=True, right=False), 4)
        self.assertEqual(warnings, [])
        self.assertEqual((forward[0].subject, forward[0].object), ("alpha", "data.row"))
        self.assertEqual((reverse[0].subject, reverse[0].object), ("data.row", "alpha"))
        self.assertEqual(forward[0].cells, reverse[0].cells[::-1])
        self.assertEqual(reverse[0].page, 4)

    def test_no_guessing_from_labels_for_ambiguous_connections(self) -> None:
        for image in (_drawing(right=False), _drawing(left=True), _drawing(broken=True)):
            with self.subTest(), patch.object(diagram, "_label") as ocr:
                candidates, warnings = diagram.extract_diagram(image, 1)
                self.assertEqual(candidates, [])
                self.assertIn("DIAGRAM_AMBIGUOUS_ARROW", warnings)
                ocr.assert_not_called()

    @unittest.skipUnless(shutil.which("tesseract"), "Requires Tesseract with eng language data")
    def test_bad_row_cannot_borrow_direction_from_valid_row(self) -> None:
        image = Image.new("RGB", (850, 400), "white")
        image.paste(_drawing(right=False), (0, 0))
        image.paste(_drawing(), (0, 200))
        candidates, warnings = diagram.extract_diagram(image, 1)
        self.assertEqual(warnings, ["DIAGRAM_AMBIGUOUS_ARROW"])
        self.assertEqual(len(candidates), 1)
        self.assertGreater(candidates[0].bbox[1], 0.5)

    def test_missing_node_or_unknown_relation_yields_no_fact(self) -> None:
        single = _drawing().crop((0, 0, 500, 200))
        self.assertEqual(diagram.extract_diagram(single, 1), ([], ["DIAGRAM_AMBIGUOUS_ROW"]))
        unknown = ("READS", (0.0, 0.0, 1.0, 1.0))
        with patch.object(diagram, "_label", return_value=unknown):
            self.assertEqual(
                diagram.extract_diagram(_drawing(), 1), ([], ["DIAGRAM_UNREADABLE_LABEL"])
            )

    def test_no_boxes(self) -> None:
        blank = Image.fromarray(np.zeros((250, 400, 3), dtype=np.uint8))
        self.assertEqual(diagram.extract_diagram(blank, 2), ([], ["DIAGRAM_NO_PAIRS"]))
