"""Regression checks for the experiment. These fixtures are not observations."""

import unittest
from copy import deepcopy
from decimal import Decimal

from tests.demo.tco import wait_seconds
from tests.explanations.blind import TASKS, compare, variant
from tests.explanations.score import Row, fixed, markers, paired, proof


def sql() -> Row:
    return dict(
        scope="TEAM",
        status="DONE",
        verdict="BLOCK",
        explanation_mode="TEMPLATE",
        findings=[
            dict(
                outcome="VIOLATION",
                rule="DB-01",
                file="apps/checkout/sql/change.sql",
                reason="Запись в billing.invoice.",
                sources=[{"document": "owners", "page": 2, "png_sha256": "a" * 64}],
            )
        ],
    )


class ExplanationMeasurementTests(unittest.TestCase):
    def test_default_order_uses_original_approved_page(self) -> None:
        row = sql()
        original = deepcopy(row)
        result = fixed(row)
        assert result
        self.assertEqual(row, original)
        self.assertIn("DB-01, стр. 2.", result[0])
        self.assertNotIn("billing.invoice", result[0])
        f = row["findings"][0]
        self.assertEqual(markers("O01", f, f["reason"])["object_named"], 1)
        self.assertEqual(markers("O01", f, "DB-01, стр. 1.")["rule_and_page"], 0)
        f["sources"] = []
        self.assertIsNone(fixed(row))

    def test_only_text_and_mode_can_change(self) -> None:
        first = sql()
        second = sql()
        second["explanation_mode"] = "MODEL"
        second["findings"][0]["reason"] = "Other text"
        self.assertEqual(proof(first), proof(second))
        second["findings"][0]["sources"][0]["png_sha256"] = "b" * 64
        self.assertNotEqual(proof(first), proof(second))

    def test_delta_is_computed_within_pair_and_includes_skips(self) -> None:
        data = paired([(1000, 10000), (7000, 7000), (9000, 1000)])
        self.assertEqual(data["delta"]["p50_ms"], 0)
        self.assertEqual(data["delta"]["p95_ms"], 9)
        stats = dict(all_pairs=data, attempted_delta_us=9000, skipped_delta_us=-8000)
        self.assertEqual(wait_seconds(stats), Decimal(1) / 3000)

    def test_blind_forms_are_complementary(self) -> None:
        for idx in range(len(TASKS)):
            self.assertNotEqual(variant(1, idx), variant(2, idx))
        answers = [dict(case=k, correct=True, ms=1000) for k in TASKS]
        pair = [dict(form=i, answers=answers) for i in (1, 2)]
        self.assertEqual(compare(pair)["gguf"]["correct"], len(TASKS))
        with self.assertRaises(ValueError):
            compare([pair[0], pair[0]])
