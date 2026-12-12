import json
import unittest

from archguard.policy.cdc import evaluate_cdc, is_table_name
from archguard.policy.models import CaptureDelta, CapturePolicy, FileChange

POLICY = CapturePolicy("status", frozenset({"notification.outbox"}), "adr-cdc@1#p1.2")
BASE = '{"include":["notification.outbox"],"topic":"notification.status"}'


def _change(after: str, *, before: str = BASE, path: str = "cdc/status.json") -> FileChange:
    return FileChange(
        path,
        before,
        after,
        tuple(range(1, after.count("\n") + 2)),
        tuple(range(1, before.count("\n") + 2)),
    )


class CdcPolicyTests(unittest.TestCase):
    def test_exact_table_names(self) -> None:
        for value in ("notification.outbox", "A_0.B_1", "_a._b"):
            self.assertTrue(is_table_name(value))
        for value in ("a", "a.b.c", ".x", "a.*", "a.b\n", "а.b", "a.0b", "a.b;"):
            self.assertFalse(is_table_name(value))

    def test_added_tables_and_source_lines_with_escaped_strings(self) -> None:
        after = r"""{
            "topic": "notification.delivery",
            "inc\u006cude": [
                "notification.outbox",
                "notification.\u0064elivery",
                "audit.record",
                "audit.record"
            ]
        }"""
        change = _change(after)
        delta, findings = evaluate_cdc(change, POLICY)
        self.assertEqual(
            delta,
            CaptureDelta(
                "status",
                ("audit.record", "notification.delivery"),
                (),
                "notification.status",
                "notification.delivery",
            ),
        )
        self.assertEqual(
            [(f.table, f.line) for f in findings],
            [("audit.record", 6), ("notification.delivery", 5)],
        )
        for finding in findings:
            self.assertEqual(finding.file, change.path)
            self.assertEqual(finding.outcome, "VIOLATION")
            self.assertEqual(finding.source, POLICY.source)
            self.assertEqual(finding.rule, "CDC-01")

    def test_connector_is_selected_by_policy(self) -> None:
        change = _change(
            '{"include":["notification.delivery"],"topic":"audit.events"}',
            before='{"include":["audit.record"],"topic":"audit.events"}',
            path="cdc/audit.json",
        )
        delta, findings = evaluate_cdc(change, POLICY)
        self.assertEqual(findings, ())
        self.assertEqual(
            delta,
            CaptureDelta(
                "audit",
                ("notification.delivery",),
                ("audit.record",),
                "audit.events",
                "audit.events",
            ),
        )
        other_policy = CapturePolicy("audit", frozenset({"audit.record"}), "adr-audit@1#p2.1")
        _, findings = evaluate_cdc(change, other_policy)
        self.assertEqual(findings[0].outcome, "VIOLATION")
        self.assertEqual(findings[0].source, other_policy.source)

    def test_existing_violation_is_not_new_when_topic_or_order_changes(self) -> None:
        change = _change(
            '{"include":["b.t","a.t"],"topic":"other"}',
            before='{"include":["a.t","b.t"],"topic":"events"}',
        )
        self.assertEqual(
            evaluate_cdc(change, POLICY), (CaptureDelta("status", (), (), "events", "other"), ())
        )

    def test_mixed_known_and_unknown_values_preserve_evidence(self) -> None:
        change = _change("""{
            "include": [
              "${PRIVATE_MARKER}",
              "b.t"
            ],
            "topic": "t"
        }""")
        delta, findings = evaluate_cdc(change, POLICY)
        self.assertIsNone(delta)
        self.assertEqual(
            [(f.outcome, f.line) for f in findings], [("VIOLATION", 4), ("UNCERTAIN", 3)]
        )
        self.assertEqual(findings[0].table, "b.t")
        self.assertNotIn("PRIVATE_MARKER", repr(findings))

    def test_unknown_topic_does_not_hide_added_table(self) -> None:
        delta, findings = evaluate_cdc(_change('{"include":["b.t"],"topic":"${TOPIC}"}'), POLICY)
        self.assertIsNone(delta)
        self.assertEqual([f.outcome for f in findings], ["VIOLATION", "UNCERTAIN"])

    def test_unknown_base_cannot_prove_a_new_violation(self) -> None:
        for before in ("{}", "{", '{"include":["${CAPTURE}"],"topic":"events"}'):
            with self.subTest(before=before):
                change = _change('{"include":["b.t"],"topic":"events"}', before=before)
                delta, findings = evaluate_cdc(change, POLICY)
                self.assertIsNone(delta)
                self.assertEqual([f.outcome for f in findings], ["UNCERTAIN"])

    def test_invalid_or_ambiguous_documents_require_review(self) -> None:
        for text in (
            "",
            "[]",
            "true",
            "{}",
            BASE + "{}",
            "{",
            '{"include":[],"topic":"t"}',
            '{"include":"a.b","topic":"t"}',
            '{"include":["a.*"],"topic":"t"}',
            '{"include":["notification.outbox"],"unexpected":1,"topic":"t"}',
            '{"include":["notification.outbox"],"topic":""}',
            '{"include":["notification.outbox"]}',
            '{"include":[null,0,true,{},["b.t"]],"topic":"t"}',
            '{"include":[NaN],"topic":"t"}',
            '{"include":["b.t"],"include":["notification.outbox"],"topic":"t"}',
            r'{"include":["a.b"],"inclu\u0064e":["c.d"],"topic":"t"}',
            '{"include":["notification.outbox"],"topic":"t","topic":"x"}',
            '{"include":["${CAPTURE}"],"topic":"t"}',
            json.dumps({"include": ["\ud800"], "topic": "t"}),
            "[" * 2000 + "]" * 2000,
        ):
            with self.subTest(text=text[:80]):
                delta, findings = evaluate_cdc(_change(text), POLICY)
                self.assertIsNone(delta)
                self.assertEqual([f.outcome for f in findings], ["UNCERTAIN"])
                self.assertIsNone(findings[0].source)

    def test_invalid_json_marks_changed_line(self) -> None:
        change = _change('{\n"include":["notification.outbox"],\n"topic":???\n}')
        self.assertEqual(evaluate_cdc(change, POLICY)[1][0].line, 3)

    def test_deleted_field_anchors_to_remaining_document(self) -> None:
        change = FileChange("cdc/status.json", BASE, "{}", (), (2,))
        self.assertEqual(evaluate_cdc(change, POLICY)[1][0].line, 1)

    def test_unrecognized_path_is_not_approved(self) -> None:
        delta, findings = evaluate_cdc(_change(BASE, path="unknown.json"), POLICY)
        self.assertIsNone(delta)
        self.assertEqual([f.outcome for f in findings], ["UNCERTAIN"])
