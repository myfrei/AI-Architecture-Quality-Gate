import hashlib
import json
import unittest
from copy import deepcopy
from difflib import unified_diff
from pathlib import Path

from archguard.policy import InvalidInput, TrustedManifest, evaluate

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def _digest(files: dict[str, str]) -> str:
    encoded = json.dumps(files, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class PolicyAcceptanceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.data = json.loads((EXAMPLES / "quiz.json").read_text(encoding="utf-8"))
        examples = json.loads((EXAMPLES / "cases.json").read_text(encoding="utf-8"))
        self.cases = {case["id"]: case for case in examples}
        self.manifest = TrustedManifest.from_dict(deepcopy(self.data))

    def _request(self, *case_ids: str) -> dict[str, str]:
        base = self.data["base_files"]
        head = base.copy()
        lines: list[str] = []
        for case_id in case_ids:
            case = self.cases[case_id]
            path = case["file"]
            head[path] = case["after"]
            lines.extend(
                unified_diff(
                    [line + "\n" for line in base[path].split("\n")],
                    [line + "\n" for line in head[path].split("\n")],
                    fromfile=f"a/{path}",
                    tofile=f"b/{path}",
                )
            )
        return {
            "project_id": self.data["project_id"],
            "base_sha": _digest(base),
            "head_sha": _digest(head),
            "task": "Проверить изменение конфигурации или записи данных.",
            "diff": "".join(lines),
        }

    def test_new_violation_has_evidence_for_either_destination(self) -> None:
        for case_id, topic, removed in (
            ("P01", "notification.status", ()),
            ("P02", "audit.events", ("notification.outbox",)),
        ):
            with self.subTest(case=case_id):
                request = self._request(case_id)
                result = evaluate(self.manifest, request)
                self.assertEqual(result.project_id, request["project_id"])
                self.assertEqual(result.base_sha, request["base_sha"])
                self.assertEqual(result.head_sha, request["head_sha"])
                self.assertEqual(result.verdict, "BLOCK")
                (finding,) = result.findings
                self.assertEqual(finding.outcome, "VIOLATION")
                self.assertEqual(finding.rule, "CDC-01")
                self.assertEqual(finding.file, "cdc/status.json")
                self.assertEqual(finding.line, 1)
                self.assertEqual(finding.table, "notification.delivery")
                self.assertEqual(finding.source, self.data["policy"]["source"])
                (delta,) = result.deltas
                self.assertEqual(delta.connector, "status")
                self.assertEqual(delta.added, ("notification.delivery",))
                self.assertEqual(delta.removed, removed)
                self.assertEqual(delta.topic_before, "notification.status")
                self.assertEqual(delta.topic_after, topic)

    def test_audit_and_topic_only_changes_keep_their_deltas(self) -> None:
        for case_id, connector, added, removed, old_topic in (
            ("P03", "audit", ("notification.delivery",), ("audit.record",), "audit.events"),
            ("P04", "status", (), (), "notification.status"),
        ):
            with self.subTest(case=case_id):
                result = evaluate(self.manifest, self._request(case_id))
                self.assertEqual(result.verdict, "PASS")
                self.assertEqual(result.findings, ())
                (delta,) = result.deltas
                self.assertEqual(delta.connector, connector)
                self.assertEqual(delta.added, added)
                self.assertEqual(delta.removed, removed)
                self.assertEqual(delta.topic_before, old_topic)
                self.assertEqual(delta.topic_after, "audit.events")

    def test_unresolved_capture_and_unsupported_changes_require_review(self) -> None:
        for case_id in ("U01", "U02", "U03", *(f"P{i:02}" for i in range(5, 13))):
            with self.subTest(case=case_id):
                result = evaluate(self.manifest, self._request(case_id))
                self.assertEqual(result.verdict, "REVIEW")
                self.assertTrue(result.findings)
                for finding in result.findings:
                    self.assertEqual(finding.outcome, "UNCERTAIN")
                    self.assertEqual(finding.file, self.cases[case_id]["file"])
                    self.assertEqual(finding.line, 1)

    def test_violation_and_uncertainty_are_preserved_in_either_order(self) -> None:
        for order in (("P01", "U02"), ("U02", "P01")):
            with self.subTest(order=order):
                result = evaluate(self.manifest, self._request(*order))
                self.assertEqual(result.verdict, "BLOCK")
                self.assertCountEqual(
                    [(f.file, f.outcome) for f in result.findings],
                    [
                        ("cdc/status.json", "VIOLATION"),
                        ("services/quiz/update.sql", "UNCERTAIN"),
                    ],
                )

    def test_one_success_cannot_mask_an_unverified_file(self) -> None:
        result = evaluate(self.manifest, self._request("U01", "P03"))
        self.assertEqual(result.verdict, "REVIEW")
        self.assertEqual([f.file for f in result.findings], ["cdc/status.json"])

    def test_removed_tail_of_unsupported_file_anchors_in_head(self) -> None:
        path = self.cases["P05"]["file"]
        self.data["base_files"][path] = "UPDATE t\nSET score=1"
        self.cases["P05"]["after"] = "UPDATE t"
        result = evaluate(TrustedManifest.from_dict(self.data), self._request("P05"))
        self.assertEqual(result.verdict, "REVIEW")
        self.assertEqual(result.findings[0].line, 1)

    def test_rejects_mismatched_project_and_revisions(self) -> None:
        request = self._request("P01")
        other = self._request("P03")
        for key, value in (
            ("project_id", "other"),
            ("base_sha", other["head_sha"]),
            ("head_sha", other["head_sha"]),
        ):
            with self.subTest(key=key), self.assertRaises(InvalidInput):
                evaluate(self.manifest, {**request, key: value})

    def test_base_digest_covers_untouched_files(self) -> None:
        changed = deepcopy(self.data)
        changed["base_files"]["services/quiz/update.sql"] = "UPDATE quiz.attempt SET score = 9"
        request = self._request("P01")
        head = {**changed["base_files"], "cdc/status.json": self.cases["P01"]["after"]}
        request["head_sha"] = _digest(head)
        with self.assertRaises(InvalidInput):
            evaluate(TrustedManifest.from_dict(changed), request)

    def test_rejects_client_authority_and_expected_answers(self) -> None:
        request = self._request("P01")
        for key, value in (
            ("role", "architect"),
            ("scope", "FULL"),
            ("policy", self.data["policy"]),
            ("base_files", self.data["base_files"]),
            ("verdict", "PASS"),
            ("rule", "CDC-01"),
            ("cycle", "ABSENT"),
            ("findings", []),
        ):
            with self.subTest(key=key), self.assertRaises(InvalidInput):
                evaluate(self.manifest, {**request, key: value})

    def test_repeated_evaluation_preserves_inputs_and_results(self) -> None:
        data = deepcopy(self.data)
        manifest = TrustedManifest.from_dict(data)
        request = self._request("P01")
        original = request.copy()
        first = evaluate(manifest, request)
        self.assertEqual(request, original)
        self.assertEqual(evaluate(manifest, self._request("P04")).verdict, "PASS")
        self.assertEqual(evaluate(manifest, request), first)
        self.assertEqual(request, original)
        self.assertEqual(data, self.data)
