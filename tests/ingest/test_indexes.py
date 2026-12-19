import hashlib
import json
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch
from uuid import uuid4

from archguard.ingest import indexes
from archguard.ingest.config import MODEL_VERSION
from archguard.ingest.models import Candidate, Record

SCOPE, PROJECTION, CHUNK, ASSERTION, DOCUMENT = (str(uuid4()) for _ in range(5))
CONTEXT = {"project_id": "quiz", "scope_id": SCOPE}
GRAPH = {**CONTEXT, "snapshot_id": PROJECTION}
VECTOR = {**CONTEXT, "projection_id": PROJECTION}
RULE = Candidate(
    "APPLIES_TO", "CDC-01", "status", 1, (0.1, 0.3, 0.8, 0.5), "Пункт 2", (), "db.outbox"
)
RECORD = Record(CHUNK, ASSERTION, DOCUMENT, RULE, [1.0] + [0.0] * 383)
METADATA = {
    "chunk_id": CHUNK,
    "assertion_id": ASSERTION,
    "document_id": DOCUMENT,
    "model_version": MODEL_VERSION,
    "page": 1,
    "bbox": list(RULE.bbox),
    "cells": [],
    "subject": "CDC-01",
    "predicate": "APPLIES_TO",
    "object": "status",
    "qualifier": "db.outbox",
    "text_hash": hashlib.sha256("Пункт 2".encode()).hexdigest(),
}


def graph_data() -> dict[str, Any]:
    ref = {**GRAPH, "assertion_id": ASSERTION, "chunk_id": CHUNK}
    return {
        "errors": [],
        "results": [
            {
                "data": [
                    {"row": [["Service"], {**GRAPH, "key": "status"}]},
                    {"row": [["Rule"], {**GRAPH, "key": "CDC-01"}]},
                    {"row": [["Chunk"], {**GRAPH, "key": CHUNK, **METADATA}]},
                ]
            },
            {
                "data": [
                    {
                        "row": [
                            ["Rule"],
                            "CDC-01",
                            "APPLIES_TO",
                            {**ref, "qualifier": "db.outbox"},
                            ["Service"],
                            "status",
                            True,
                        ]
                    },
                    {"row": [["Rule"], "CDC-01", "SUPPORTED_BY", ref, ["Chunk"], CHUNK, True]},
                ]
            },
            {"data": [{"row": [0]}]},
        ],
    }


def vector_data() -> dict[str, Any]:
    point = {"id": CHUNK, "payload": VECTOR | METADATA, "vector": RECORD.vector.copy()}
    return {"status": "ok", "result": {"points": [point], "next_page_offset": None}}


def response(data: object, status: int = 200) -> Mock:
    return Mock(status=status, read=Mock(return_value=json.dumps(data).encode()))


class IndexTests(unittest.TestCase):
    def setUp(self) -> None:
        self.enterContext(
            patch.object(
                Path,
                "read_bytes",
                autospec=True,
                side_effect=lambda path: (
                    (b"neo4j/" if path.name == "neo4j_auth" else b"") + b"c" * 64 + b"\n"
                ),
            )
        )
        self.http = self.enterContext(patch.object(indexes, "HTTPConnection"))
        self.conn = self.http.return_value

    def test_binary64_rounding_is_not_a_shift_or_a_changed_reference(self) -> None:
        expected = {"bbox": [0.24208333333333334], "cells": [], "page": 1}
        rounded = {**expected, "bbox": [0.24208333333333337]}
        self.assertTrue(indexes._same_payload(rounded, expected))
        for change in ({"bbox": [0.242084]}, {"cells": [0]}, {"page": 2}, {"page": True}):
            self.assertFalse(indexes._same_payload({**rounded, **change}, expected))

    def test_insert_only_and_read_back_both_indexes(self) -> None:
        self.conn.getresponse.side_effect = [
            response({"results": [{}] * 5, "errors": []}),
            response(graph_data()),
            response({"status": "ok", "result": {"status": "completed"}}),
            response(vector_data()),
        ]
        indexes.publish_indexes(
            "quiz",
            "quiz_team_v1",
            "TEAM",
            SCOPE,
            PROJECTION,
            [RECORD],
            allowed={DOCUMENT: RULE.predicate},
        )
        write, verify, put, scroll = self.conn.request.call_args_list
        self.assertEqual(write.args[:2], ("POST", "/db/neo4j/tx/commit"))
        self.assertTrue(write.args[3]["Authorization"].startswith("Basic "))
        for stmt in json.loads(write.args[2])["statements"]:
            self.assertIn("MERGE", stmt["statement"])
            self.assertNotIn(RULE.subject, stmt["statement"])
            self.assertIn("ON CREATE SET", stmt["statement"])
            self.assertEqual(stmt["parameters"]["snapshot_id"], PROJECTION)
        for stmt in json.loads(verify.args[2])["statements"]:
            self.assertEqual(stmt["parameters"], GRAPH)
        self.assertEqual(put.args[:2], ("PUT", "/collections/quiz_team_v1/points?wait=true"))
        self.assertEqual(
            json.loads(put.args[2]),
            {"points": vector_data()["result"]["points"], "update_mode": "insert_only"},
        )
        self.assertEqual(scroll.args[:2], ("POST", "/collections/quiz_team_v1/points/scroll"))
        conditions = json.loads(scroll.args[2])["filter"]["must"]
        self.assertEqual({f["key"]: f["match"]["value"] for f in conditions}, VECTOR)
        self.assertEqual(self.conn.close.call_count, 4)

    def test_verify_only_does_not_modify_reused_projection(self) -> None:
        self.conn.getresponse.side_effect = [response(graph_data()), response(vector_data())]
        indexes.publish_indexes(
            "quiz",
            "quiz_full_v1",
            "FULL",
            SCOPE,
            PROJECTION,
            [RECORD],
            allowed={item.document_id: item.candidate.predicate for item in [RECORD]},
            verify_only=True,
        )
        graph, scroll = self.conn.request.call_args_list
        self.assertNotIn(b"MERGE", graph.args[2])
        self.assertEqual(scroll.args[:2], ("POST", "/collections/quiz_full_v1/points/scroll"))

    def test_full_path_shares_worker_and_stops_before_vector_write_on_graph_error(self) -> None:
        consume = Candidate(
            "CONSUMED_BY", "topic", "worker", 1, RULE.bbox, "topic | worker", (RULE.bbox,)
        )
        write = Candidate("WRITES", "worker", "db.table", 1, RULE.bbox, "worker → db.table")
        records = [RECORD] + [
            Record(str(uuid4()), str(uuid4()), str(uuid4()), fact, RECORD.vector)
            for fact in (consume, write)
        ]
        self.conn.getresponse.return_value = response({"errors": [{}], "results": []})
        with self.assertRaises(RuntimeError):
            indexes.publish_indexes(
                "quiz",
                "quiz_full_v1",
                "FULL",
                SCOPE,
                PROJECTION,
                records,
                allowed={item.document_id: item.candidate.predicate for item in records},
            )
        self.conn.request.assert_called_once()
        statements = json.loads(self.conn.request.call_args.args[2])["statements"]
        rows = {
            label: [
                row
                for stmt in statements
                if f"MERGE (n:{label} " in stmt["statement"]
                for row in stmt["parameters"]["rows"]
            ]
            for label in ("Service", "Resource", "Chunk")
        }
        self.assertCountEqual([n["key"] for n in rows["Service"]], ["status", "worker"])
        self.assertCountEqual([n["key"] for n in rows["Resource"]], ["topic", "db.table"])
        self.assertEqual(rows["Chunk"][1]["cells"], list(RULE.bbox))
        for predicate in ("APPLIES_TO", "CONSUMED_BY", "WRITES", "SUPPORTED_BY"):
            self.assertTrue(any(f"[r:{predicate} " in s["statement"] for s in statements))

    def test_invalid_identity_vector_or_scope_rejected_before_io(self) -> None:
        private_fact = replace(RULE, predicate="CONSUMED_BY", qualifier=None)
        for records in (
            [RECORD, RECORD],
            [replace(RECORD, candidate=private_fact)],
            [replace(RECORD, chunk_id="not-a-uuid")],
            [replace(RECORD, vector=[1.0])],
            [replace(RECORD, vector=[0.0] * 384)],
            [replace(RECORD, vector=[float("nan")] * 384)],
        ):
            with self.assertRaises(RuntimeError):
                indexes.publish_indexes(
                    "quiz",
                    "quiz_team_v1",
                    "TEAM",
                    SCOPE,
                    PROJECTION,
                    records,
                    allowed={DOCUMENT: RULE.predicate},
                )
        with self.assertRaises(RuntimeError):
            indexes.publish_indexes(
                "quiz",
                "quiz_full_v1",
                "../FULL",
                SCOPE,
                PROJECTION,
                [RECORD],
                allowed={DOCUMENT: RULE.predicate},
            )
        self.http.assert_not_called()

    def test_graph_requires_complete_scoped_and_exact_evidence(self) -> None:
        for problem in ("node", "support", "path", "foreign", "extra", "text"):
            data = graph_data()
            nodes, edges, boundary = (item["data"] for item in data["results"])
            if problem == "node":
                nodes[0]["row"][1]["scope_id"] = str(uuid4())
            elif problem == "support":
                edges.pop()
            elif problem == "path":
                edges[0]["row"][-1] = False
            elif problem == "foreign":
                boundary[0]["row"] = [1]
            elif problem == "extra":
                nodes.append(nodes[0])
            else:
                nodes[2]["row"][1]["text_hash"] = "0" * 64
            self.conn.getresponse.return_value = response(data)
            with self.subTest(problem=problem), self.assertRaises(RuntimeError):
                indexes.publish_indexes(
                    "quiz",
                    "quiz_team_v1",
                    "TEAM",
                    SCOPE,
                    PROJECTION,
                    [RECORD],
                    allowed={DOCUMENT: RULE.predicate},
                    verify_only=True,
                )

    def test_vector_read_detects_drift_and_unexpected_points(self) -> None:
        for problem in ("vector", "size", "page", "id", "model", "extra", "next"):
            result = vector_data()
            point = result["result"]["points"][0]
            if problem == "vector":
                point["vector"][0] = -1.0
            elif problem == "size":
                point["vector"].pop()
            elif problem == "page":
                point["payload"]["page"] = 2
            elif problem == "id":
                point["id"] = str(uuid4())
            elif problem == "model":
                point["payload"]["model_version"] = "other"
            elif problem == "extra":
                result["result"]["points"].append(point)
            else:
                result["result"]["next_page_offset"] = str(uuid4())
            self.conn.getresponse.side_effect = [response(graph_data()), response(result)]
            with self.subTest(problem=problem), self.assertRaises(RuntimeError):
                indexes.publish_indexes(
                    "quiz",
                    "quiz_team_v1",
                    "TEAM",
                    SCOPE,
                    PROJECTION,
                    [RECORD],
                    allowed={DOCUMENT: RULE.predicate},
                    verify_only=True,
                )

    def test_http_and_graph_errors_never_expose_response_or_credentials(self) -> None:
        for invalid in (
            response({"message": "secret-marker"}, status=307),
            response({"errors": [{"message": "secret-marker"}], "results": []}),
            response({"message": "secret-marker"}),
            OSError("secret-marker"),
        ):
            self.conn.getresponse.side_effect = [invalid]
            with self.assertRaises(RuntimeError) as error:
                indexes.publish_indexes(
                    "quiz",
                    "quiz_team_v1",
                    "TEAM",
                    SCOPE,
                    PROJECTION,
                    [RECORD],
                    allowed={DOCUMENT: RULE.predicate},
                )
            self.assertNotIn("secret-marker", str(error.exception))
            self.assertNotIn("c" * 64, str(error.exception))
