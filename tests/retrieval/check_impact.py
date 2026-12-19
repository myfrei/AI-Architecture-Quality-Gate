"""Black-box checks against a published demonstration package. Never send answer labels."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from examples.quiz.request import build  # noqa: E402


class ImpactChecks(unittest.TestCase):
    project: str

    def review(self, case: str, scope: str = "FULL") -> dict[str, Any]:
        result = subprocess.run(
            [
                sys.executable,
                "-B",
                "infra/review.py",
                "--project",
                self.project,
                "--project-id",
                "quiz",
                "--scope",
                scope,
            ],
            cwd=ROOT,
            input=json.dumps(build(case)),
            capture_output=True,
            timeout=300,
            text=True,
        )
        self.assertIn(result.returncode, (0, 1, 2), result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["scope"], scope)
        self.assertEqual(result.returncode, {"PASS": 0, "BLOCK": 1, "REVIEW": 2}[report["verdict"]])
        self.assertLessEqual(len(report["context"]), 4)
        if scope == "FULL":
            self.assertTrue(report["context"] or report["evidence"])
        return dict(report)

    def test_examples(self) -> None:
        for case in json.loads((ROOT / "examples/quiz/cases.json").read_text(encoding="utf-8")):
            with self.subTest(case=case["id"]):
                report = self.review(case["id"])
                self.assertEqual(report["verdict"], case["verdict"])
                self.assertEqual(report.get("capture_cycle"), case["cycle"])
                if case["rule"]:
                    first = report["findings"][0]
                    self.assertEqual(first["rule"], case["rule"])
                    self.assertTrue(first["sources"])
                    self.assertEqual((first["file"], first["line"]), (case["file"], 1))
                if case["id"] == "P01":
                    first = report["findings"][0]
                    self.assertEqual(
                        first["path"],
                        [
                            "notification.delivery",
                            "status",
                            "notification.status",
                            "worker",
                            "notification.delivery",
                        ],
                    )
                    self.assertEqual(
                        [edge["type"] for edge in first["edges"]],
                        ["CAPTURED_BY", "PUBLISHES", "CONSUMED_BY", "WRITES"],
                    )
                    self.assertEqual(
                        {ref["document"] for ref in first["sources"]},
                        {"adr-cdc", "connector-table", "delivery-flow"},
                    )
                    self.assertTrue(first["edges"][0]["added"])
                    self.assertEqual(first["edges"][0]["line"], 1)
                    self.assertEqual(
                        {e["assertion_id"] for e in first["edges"][2:]},
                        {r["assertion_id"] for r in first["sources"] if r["document"] != "adr-cdc"},
                    )
                if case["id"] == "P02":
                    self.assertNotIn("path", report["findings"][0])

    def test_scope_switches(self) -> None:
        before = self.review("P01")
        team = self.review("P01", "TEAM")
        self.assertEqual(team["verdict"], "BLOCK")
        self.assertNotIn("worker", json.dumps(team))
        self.assertEqual([s["document"] for s in team["evidence"]], ["adr-cdc"])
        self.assertEqual(before, self.review("P01"))
        sockets = self.review("P09", "TEAM")
        self.assertEqual(sockets["verdict"], "REVIEW")
        self.assertEqual(sockets["findings"][0]["sources"], [])
        self.assertEqual(sockets["findings"][0]["file"], "services/worker/routes.json")
        self.assertNotIn("worker", json.dumps(sockets).replace("services/worker/routes.json", ""))
        self.assertFalse(sockets["context"])
        for result in (team, sockets):
            self.assertNotIn("capture_cycle", result)
            encoded = json.dumps(result)
            for hidden in (
                "connector-table",
                "delivery-flow",
                "WS-01",
                "sockets",
                "gateway",
                "QUARTZ-27",
                before["revision"],
            ):
                self.assertNotIn(hidden, encoded)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True)
    ImpactChecks.project = parser.parse_args().project
    unittest.main(argv=[sys.argv[0]], verbosity=2)
