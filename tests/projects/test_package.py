import json
import shutil
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any

from examples.quiz.export import export

from archguard.ingest.batch import projection_manifest
from archguard.projects.package import load

ROOT = Path(__file__).resolve().parents[2]


class Packages(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "project"
        shutil.copytree(ROOT / "examples/orders", self.root)

    def test_orders(self) -> None:
        project, raw = load(self.root)
        self.assertEqual(project.roles, {"ownership": "owners"})
        self.assertEqual(project.policy, {})
        self.assertEqual(project.examples, {})
        self.assertEqual(raw.keys(), project.hashes.keys())
        self.assertEqual(project.version, load(self.root)[0].version)
        path = self.root / "base" / next(iter(project.files))
        path.write_text("UPDATE checkout.orders SET quantity = 2")
        changed, _ = load(self.root)
        self.assertNotEqual(changed.version, project.version)
        self.assertNotEqual(changed.base_sha, project.base_sha)
        self.assertEqual(changed.rules_sha, project.rules_sha)

    def test_reject_configuration_errors(self) -> None:
        path = self.root / "project.json"
        initial = path.read_text()
        for section, key, value in (
            ("files", "parser", "python"),
            ("files", "path", "../project.json"),
            ("files", "service", None),
            ("sources", "file", "sources/../../doc.pdf"),
            ("sources", "extractor", "consumers.pdf.v1"),
            ("sources", "scope", "PUBLIC"),
            ("rules", "bindings", {"ownership": "missing"}),
            ("rules", "type", "custom"),
            ("rules", "id", "UNKNOWN"),
            ("rules", "prompt", "hello"),
            ("", "schema_version", True),
            ("", "members", []),
            ("", "project_id", "../default"),
        ):
            with self.subTest(section=section, key=key), self.assertRaises(ValueError):
                data: dict[str, Any] = json.loads(initial)
                row = data[section][0] if section else data
                row[key] = value
                path.write_text(json.dumps(data))
                load(self.root)
        for group in ("rules", "files", "sources"):
            data = json.loads(initial)
            data[group] *= 2
            path.write_text(json.dumps(data))
            with self.assertRaises(ValueError):
                load(self.root)
        path.write_text('{"schema_version":1,' + initial[1:])
        with self.assertRaises(ValueError):
            load(self.root)

    def test_private_configuration_does_not_change_team_projection(self) -> None:
        target = self.root.parent / "demo"
        export(target)
        demo, _ = load(target)
        config = json.loads(json.dumps(demo.config))
        closed = next(s for s in config["sources"] if s["scope"] == "FULL")
        closed["title"] = "Новый реестр"
        changed = replace(demo, config=config)
        docs = {k: {"sha256": v} for k, v in demo.hashes.items()}
        for scope in ("TEAM", "FULL"):
            a = projection_manifest({"documents": docs, "package": demo.version}, scope, demo)
            b = projection_manifest({"documents": docs, "package": changed.version}, scope, changed)
            self.assertEqual(a == b, scope == "TEAM")
        other = replace(demo, config={**demo.config, "project_id": "other"})
        self.assertNotEqual(
            projection_manifest({"documents": docs}, "TEAM", demo),
            projection_manifest({"documents": docs}, "TEAM", other),
        )

    def test_links(self) -> None:
        file = self.root / "sources/table-owners.pdf"
        file.unlink()
        file.symlink_to(ROOT / "examples/orders/sources/table-owners.pdf")
        with self.assertRaises(ValueError):
            load(self.root)

    def test_demo_adapter_and_verified_examples(self) -> None:
        target = self.root.parent / "demo"
        export(target)
        demo, _ = load(target)
        self.assertEqual(len(demo.sources), 5)
        self.assertEqual(len(demo.examples), 15)
        self.assertEqual(
            demo.base_sha, "1515a1be90a130e5d0f8e4cf8a2c620e520a4295be357ace8aed02bbf9e6dfa3"
        )
        for field in ("expected", "head_sha", "project_id"):
            data = json.loads(json.dumps(demo.examples))
            data["P01"][field] = "0" * 64
            (target / "requests.json").write_text(json.dumps(data))
            with self.assertRaises(ValueError):
                load(target)
