"""A worker requests bounded rows; the graph service owns all query text."""

import json
import socket
import unittest
from typing import Any
from unittest.mock import patch
from uuid import uuid4

from archguard import graph_reader, ipc
from archguard.ingest.config import MAX_FACTS


class ReaderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.request: dict[str, Any] = {
            "op": "edges",
            "project_id": "orders",
            "scope_id": str(uuid4()),
            "projection_id": str(uuid4()),
            "ids": [str(uuid4())],
            "topics": [],
        }
        self.execute = self.enterContext(
            patch.object(graph_reader, "_cypher", return_value=[{"data": [{"row": ["example"]}]}])
        )
        self.auth = self.enterContext(patch.object(graph_reader, "graph_auth", return_value="stub"))

    def test_only_parameterized_reads_and_a_server_owned_limit(self) -> None:
        for op, topics in (("edges", []), ("paths", ["orders.events"])):
            result = graph_reader.query({**self.request, "op": op, "topics": topics})
            self.assertEqual(result, [["example"]])
            (command,) = self.execute.call_args.args[1]
            self.assertTrue(command["statement"].strip().startswith("MATCH "))
            self.assertEqual(command["parameters"]["limit"], MAX_FACTS + 1)
            for key in ("project_id", "scope_id", "projection_id", "ids"):
                self.assertIn("$" + key, command["statement"])
                self.assertEqual(command["parameters"][key], self.request[key])

    def test_reject_invalid_shape_before_reading_credentials(self) -> None:
        fields: dict[str, Any]
        for fields in (
            {"op": "write"},
            {"op": {}},
            {"statement": "unknown"},
            {"limit": 0},
            {"scope_id": None},
            {"projection_id": "unknown"},
            {"project_id": 34},
            {"ids": [str(uuid4()) for _ in range(MAX_FACTS + 1)]},
            {"ids": self.request["ids"] * 2},
            {"topics": ["one"]},
            {"op": "paths", "topics": [""]},
            {"op": "paths", "topics": ["x" * 250]},
        ):
            with self.assertRaises(ValueError):
                graph_reader.query({**self.request, **fields})
        self.auth.assert_not_called()
        self.execute.assert_not_called()

    def test_transport_exposes_no_database_diagnostic(self) -> None:
        self.execute.side_effect = RuntimeError("private detail")
        left, right = socket.socketpair()
        with left, right:
            ipc.send(left, json.dumps(self.request).encode())
            graph_reader._serve(right)
            self.assertEqual(ipc.receive(left, graph_reader.MAX_REPLY), b"")
