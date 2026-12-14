"""Executable checks of the blinded protocol and offline scoring rules."""

from __future__ import annotations

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import Mock, patch

from tests.quality.score import CASES, FACTS, REQUIRED, labels

from .protocol import MODES, SCHEMA, SYSTEM, valid
from .run import batch, evidence, recalculate
from .score import CYCLE_EDGES, score


def _rows() -> list[dict[str, Any]]:
    rows = []
    gold = labels()
    for case in CASES:
        target = gold[case]
        vector = ["F01", "F06", "F08", "F10"]
        for mode, ids in zip(
            MODES, ([], vector, list(dict.fromkeys([*vector, *REQUIRED[case]]))), strict=True
        ):
            rows.append(
                {
                    "case": case,
                    "mode": mode,
                    "sources": ids,
                    "complete": mode == "graph" and target["cycle"] is not None,
                    "answer": {
                        "decision": target["verdict"],
                        "rule": target["rule"] or "NONE",
                        "cycle": target["cycle"] or "NA",
                        "citations": list(REQUIRED[case]),
                        "edges": list(CYCLE_EDGES) if case == "P01" else [],
                    },
                }
            )
    return rows


class ProtocolTests(unittest.TestCase):
    def test_blind_inputs_and_separate_pilot(self) -> None:
        payload = batch()
        self.assertEqual(len(payload["requests"]), 13)
        self.assertEqual(len({r["head_sha"] for r in payload["requests"]}), 13)
        for data in payload["requests"]:
            self.assertEqual(set(data), {"base_sha", "head_sha", "project_id", "diff", "task"})
        self.assertEqual(set(payload["snapshot"].values()), set(FACTS))

    def test_retrieval_citations_and_model_are_independent(self) -> None:
        table = score(_rows())
        self.assertEqual(table["graph"]["retrieval"]["hits"], 19)
        self.assertEqual(table["graph"]["cdc"]["grounded_correct"], 4)
        self.assertEqual(table["graph"]["paths"]["exact"], 1)
        self.assertEqual(table["graph"]["citations"]["invented_ids"], 0)
        self.assertEqual(table["diff"]["retrieval"]["hits"], 0)
        self.assertEqual(table["diff"]["citations"]["invented_ids"], 19)
        self.assertEqual(table["diff"]["cdc"]["cycle_correct"], 4)
        self.assertEqual(table["diff"]["cdc"]["grounded_correct"], 0)
        self.assertEqual(table["diff"]["tp"], 6)
        self.assertEqual(table["diff"]["tn"], 6)

    def test_reverse_missing_and_unseen_edges_are_not_proof(self) -> None:
        for edge in ("-F04", "F99", "F01", ""):
            with self.subTest(edge=edge):
                rows = _rows()
                rows[2]["answer"]["edges"] = [*CYCLE_EDGES[:-1], edge] if edge else CYCLE_EDGES[:-1]
                result = score(rows)["graph"]
                self.assertEqual(result["paths"]["exact"], 0)
                self.assertEqual(result["paths"]["forward_edges"], 3)
                self.assertEqual(result["citations"]["invented_ids"], int(edge == "F99"))
                self.assertFalse(result["cdc"]["cases"]["P01"]["grounded"])

    def test_abstentions_and_undefined_denominators(self) -> None:
        rows = _rows()
        for row in rows:
            row["answer"] = None
        result = score(rows)["vector"]
        self.assertEqual((result["fn"], result["tn"], result["review"]), (6, 6, 12))
        self.assertIsNone(result["precision"])
        self.assertIsNone(result["paths"]["direction_precision"])
        self.assertEqual(result["review_rate"], 1)

    def test_out_of_protocol_data_and_mixed_contexts_fail(self) -> None:
        self.assertFalse(valid(_rows()[0]["answer"] | {"text": "private"}))
        self.assertFalse(valid(_rows()[0]["answer"] | {"citations": ["private"]}))
        rows = _rows()
        with self.assertRaises(ValueError):
            score(rows[:-1])
        rows[2]["sources"].reverse()
        with self.assertRaises(ValueError):
            score(rows)

    def test_rescore_rejects_other_fixture_versions(self) -> None:
        directory = Path(self.enterContext(TemporaryDirectory()))
        records = _rows()
        (directory / "observations.jsonl").write_text("\n".join(map(json.dumps, records)))
        manifest = directory / "manifest.json"
        manifest.write_text(json.dumps(evidence()))
        self.assertEqual(recalculate(directory), score(records))
        for field in ("fixtures_sha256", "weights", "scope", "trial_sha256", "context"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                manifest.write_text(json.dumps(evidence() | {field: "stale"}))
                recalculate(directory)

    def test_frozen_queries_and_model_inputs_do_not_expose_targets(self) -> None:
        try:
            from archguard.ingest.config import SOURCES
            from archguard.retrieval import graph, store
            from archguard.retrieval.models import Fact, Projection, Routes
            from archguard.retrieval.reviewer import Reviewer

            from . import trial
        except ModuleNotFoundError as e:
            if e.name not in {"psycopg", "httpx", "numpy", "onnxruntime", "tokenizers"}:
                raise
            self.skipTest("Requires agent dependencies")

        facts = tuple(
            Fact(
                "assertion-" + key,
                "chunk-" + key,
                "doc-" + key,
                doc,
                1,
                page,
                (0, 0, 1, 1),
                "raw-private-text",
                subject,
                pred,
                obj,
                qualifier,
                2,
                True,
            )
            for key, (doc, page, subject, pred, obj, qualifier) in FACTS.items()
        )
        projection = Projection(
            "FULL",
            "scope",
            "id",
            "revision",
            1,
            facts,
            "quiz",
            "quiz_full_v1",
            frozenset(SOURCES),
        )
        from tests.projects.fixtures import demo

        reviewer = Reviewer(demo())
        reviewer.encoder = Mock()
        reviewer.reranker = Mock()
        reviewer.reranker.rank.return_value = ["chunk-" + x for x in ("F01", "F02", "F03", "F06")]
        self.enterContext(patch.object(Reviewer, "active", return_value=reviewer))
        self.enterContext(patch.object(trial, "_projection", return_value=projection))
        search = self.enterContext(patch.object(store, "nearest", return_value={}))
        self.enterContext(patch.object(graph, "verified", return_value=projection))
        self.enterContext(
            patch.object(
                graph,
                "routes",
                return_value=Routes((("assertion-F02", "assertion-F04"),), True),
            )
        )
        response = {
            "decision": "REVIEW",
            "rule": "NONE",
            "cycle": "UNKNOWN",
            "citations": [],
            "edges": [],
        }
        generate = self.enterContext(
            patch.object(trial, "generate", return_value=json.dumps(response))
        )
        payload = batch()
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(io.StringIO()):
            trial.experiment(payload["requests"][:2], payload["snapshot"])
        self.assertEqual(search.call_count, 2)
        self.assertEqual(generate.call_count, 4)
        self.assertEqual(len(output.getvalue().splitlines()), 3)
        seen = []
        for call in generate.call_args_list[1:]:
            prompt = call.args[0]
            self.assertEqual((prompt.system, prompt.schema), (SYSTEM, SCHEMA))
            self.assertNotIn("raw-private-text", prompt.user)
            self.assertNotIn("assertion-", prompt.user)
            fields = json.loads(prompt.user)
            self.assertEqual(
                set(fields),
                {"task", "diff", "patch_edges_with_line", "facts", "complete_routes_for_topic"},
            )
            self.assertEqual(fields["diff"], payload["requests"][1]["diff"])
            self.assertEqual(
                fields["patch_edges_with_line"]["d1"],
                ["notification.delivery", "CAPTURED_BY", "status", 1],
            )
            seen.append(list(fields["facts"]))
        self.assertEqual(
            seen, [[], ["F01", "F02", "F03", "F06"], ["F01", "F02", "F03", "F06", "F04"]]
        )
