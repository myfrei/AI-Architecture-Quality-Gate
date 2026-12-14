"""One independent package exercises the real parser and decision contract."""

import difflib
import unittest
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

from archguard.api.reports import report
from archguard.policy import InvalidInput, manifest_sha
from archguard.policy.engine import verify_request
from archguard.projects.package import Project, load
from archguard.retrieval.impact import analyze
from archguard.retrieval.models import Fact, Projection, Routes


def change(project: Project, value: str) -> dict[str, str]:
    path = next(iter(project.files))
    diff = difflib.unified_diff(
        [project.base_files[path] + "\n"], [value + "\n"], fromfile="a/" + path, tofile="b/" + path
    )
    return dict(
        project_id=project.project_id,
        task="Проверить изменение",
        base_sha=project.base_sha,
        head_sha=manifest_sha({**project.base_files, path: value}),
        diff="".join(diff),
    )


class Orders(unittest.TestCase):
    def setUp(self) -> None:
        self.p, _ = load(Path(__file__).resolve().parents[2] / "examples/orders")
        rows = tuple(
            Fact(
                str(uuid4()),
                str(uuid4()),
                "doc",
                "ownership",
                1,
                1,
                (0.0, 0.0, 1.0, 1.0),
                table,
                owner,
                "OWNS",
                table,
                None,
                2,
                False,
            )
            for owner, table in (("checkout", "checkout.orders"), ("billing", "billing.invoice"))
        )
        self.view = Projection(
            "TEAM", "team", "p", "r", 1, rows, "orders", "c", frozenset({"ownership"})
        )

    def test_only_mapped_file_and_visible_owners_can_decide(self) -> None:
        for value, expected in [
            ("UPDATE checkout.orders SET quantity = 2", "PASS"),
            ("UPDATE billing.invoice SET quantity = 2", "BLOCK"),
            ("UPDATE mystery.row SET quantity = 1", "REVIEW"),
            ("SELECT 1", "REVIEW"),
        ]:
            fields, changes = verify_request(self.p, change(self.p, value))
            raw = analyze(self.p, fields, changes, self.view, Routes(), [])
            public = report(uuid4(), raw, self.p)
            self.assertEqual(public["verdict"], expected)
            self.assertNotIn("capture_cycle", public)
            if expected == "BLOCK":
                finding = public["findings"][0]
                self.assertEqual((finding["rule"], finding["line"]), ("DB-01", 1))
                self.assertEqual(len(finding["sources"]), 1)
            missing = replace(self.view, facts=())
            self.assertEqual(
                analyze(self.p, fields, changes, missing, Routes(), [])["verdict"], "REVIEW"
            )

    def test_scope_and_project_cannot_be_submitted_as_policy(self) -> None:
        patch: Mapping[str, object]
        for patch in (
            {"scope": "FULL"},
            {"rules": []},
            {"project_id": "other"},
            {"base_sha": "0" * 64},
        ):
            with self.assertRaises(InvalidInput):
                verify_request(self.p, {**change(self.p, "SELECT 1"), **patch})
