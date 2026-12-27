"""The offline scorer must undo presentation order and reject stale prompt transcripts."""

import json
import unittest

from tests.judge import fields, score


class JudgeTests(unittest.TestCase):
    def test_blind_order_and_control_fields(self) -> None:
        tasks = score.pairs(score.ROOT)
        self.assertEqual(len(tasks), 30)
        for pair in tasks:
            left, right = pair.request(False), pair.request(True)
            for request in (left, right):
                actual = json.dumps(request["messages"])
                self.assertNotIn("gguf", actual)
                self.assertNotIn("TEMPLATE", actual)
                self.assertNotIn("MODEL", actual)
                self.assertNotIn("review_id", actual)
            if pair.task == "identity":
                self.assertEqual(left, right)
            else:
                self.assertNotEqual(left, right)

    def test_only_one_candidate_and_no_reference_in_field_prompt(self) -> None:
        for task in fields.tasks(score.ROOT):
            request = fields.request(task)
            self.assertEqual(len(request["messages"]), 2)
            self.assertEqual(request["messages"][1]["content"], task.first)
            self.assertNotIn(score.KEYS[task.case][0], request["messages"][0]["content"])
        record = json.loads((score.ROOT / "fields.json").read_text())
        record["rows"][0]["values"]["page"] = True
        with self.assertRaises(ValueError):
            fields.calculate(score.ROOT, record)

    def test_a_constant_first_position_is_not_consistency(self) -> None:
        record = json.loads((score.ROOT / "judge.json").read_text())
        for row in record["rows"]:
            row["choice"] = "A"
        total = score.calculate(score.ROOT, record)
        self.assertEqual(total["comparison"], {"template": 6, "model": 6})
        self.assertFalse(any(total["order_consistent"].values()))
        self.assertEqual(total["correct_controls"]["object"], 6)
        self.assertEqual(total["correct_controls"]["identity"], 0)

    def test_reject_stale_prompt_missing_pair_and_invalid_label(self) -> None:
        for field, value in (("choice", "PASS"), ("prompt_sha256", "x"), ("reverse", True)):
            record = json.loads((score.ROOT / "judge.json").read_text())
            record["rows"][0][field] = value
            with self.assertRaises(ValueError):
                score.calculate(score.ROOT, record)
        record["rows"].pop()
        with self.assertRaises(ValueError):
            score.calculate(score.ROOT, record)
