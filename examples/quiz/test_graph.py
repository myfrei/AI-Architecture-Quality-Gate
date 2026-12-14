"""Quiz graph export. No service or credential access."""

import unittest
from dataclasses import replace
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from examples.quiz import graph
from examples.quiz.score import FACTS

from archguard.ingest.config import SOURCES
from archguard.retrieval.models import Fact, Projection, Routes


def fixture() -> Projection:
    facts = tuple(
        Fact(
            "internal-" + key,
            "chunk-" + key,
            "document-" + key,
            doc,
            1,
            page,
            (0.0, 0.0, 1.0, 1.0),
            "private-text",
            subject,
            predicate,
            target,
            qualifier,
            sum(entry[0] == doc for entry in FACTS.values()),
            True,
        )
        for key, (doc, page, subject, predicate, target, qualifier) in FACTS.items()
    )
    return Projection(
        "FULL",
        "internal-scope",
        "internal-view",
        "r1",
        1,
        facts,
        "quiz",
        "quiz_full_v1",
        frozenset(SOURCES),
    )


class OperatorGraphTests(unittest.TestCase):
    @unittest.skipIf(find_spec("psycopg") is None, "Requires psycopg")
    def test_only_exact_verified_paths_from_one_snapshot(self) -> None:
        from archguard.retrieval import store

        full = fixture()
        known = Routes((("internal-F03", "internal-F05"), ("internal-F02", "internal-F04")), True)
        with (
            patch("archguard.ingest.database.connect") as connect,
            patch.object(store, "load", return_value=full) as load,
            patch("archguard.retrieval.graph.verified", return_value=full) as verified,
            patch("archguard.retrieval.graph.routes", return_value=known) as routes,
        ):
            paths = graph.read_routes(FACTS)
            self.assertEqual(paths, graph.ROUTES)
            connect.assert_called_once_with("agent")
            routes.assert_called_once_with(full, ["audit.events", "notification.status"])
            html = graph.render(paths)
            for label in (
                "notification.delivery",
                "F04",
                "delivery-flow.png",
                "F03",
                "audit.record",
            ):
                self.assertIn(label, html)
            for label in ("internal-", "private-text", "chunk-", "<script", "http:"):
                self.assertNotIn(label, html)
            routes.return_value = replace(known, complete=False)
            with self.assertRaises(ValueError):
                graph.read_routes(FACTS)
            routes.return_value = known
            verified.return_value = replace(full, facts=full.facts[1:])
            with self.assertRaises(ValueError):
                graph.read_routes(FACTS)
            load.return_value = verified.return_value
            with self.assertRaises(ValueError):
                graph.read_routes(FACTS)
            verified.return_value = full
            load.side_effect = [full, replace(full, epoch=2)]
            with self.assertRaises(ValueError):
                graph.read_routes(FACTS)

    def test_refuse_missing_duplicate_crossed_and_reversed_edges(self) -> None:
        for bad in (
            [["F02", "F04"]],
            [["F02", "F04"], ["F02", "F04"]],
            [["F02", "F05"], ["F03", "F04"]],
            [["F04", "F02"], ["F03", "F05"]],
        ):
            with self.subTest(paths=bad), self.assertRaises(ValueError):
                graph.render(bad)

    def test_write_only_valid_new_files_outside_repository(self) -> None:
        with TemporaryDirectory() as work, patch.object(graph, "probe") as probe:
            output = Path(work) / "routes.html"
            for project, path in (("quiz", graph.ROOT / "demo.html"), ("archguard", output)):
                with self.assertRaises(ValueError):
                    graph.export(project, path)
            probe.assert_not_called()
            probe.return_value = []
            with self.assertRaises(ValueError):
                graph.export("quiz", output)
            self.assertFalse(output.exists())
            probe.return_value = graph.ROUTES
            graph.export("quiz", output)
            self.assertEqual(output.read_text(), graph.render(graph.ROUTES))
            with self.assertRaises(FileExistsError):
                graph.export("quiz", output)
