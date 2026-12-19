import io
import json
import unittest
from contextlib import redirect_stderr
from unittest.mock import Mock, patch

from infra.qdrant import bootstrap as qdrant

COLLECTIONS = ("quiz_team_v1", "quiz_full_v1")
ADMIN, READER = "a" * 64, "b" * 64
FIELDS = ("project_id", "scope_id", "projection_id", "chunk_id")
NO_ALIASES = b'{"result":{"aliases":[]}}'


def schema(
    size: int = 384,
    fields: tuple[str, ...] = FIELDS,
    kind: str = "keyword",
    status: str = "green",
    optimizer_status: object = "ok",
) -> bytes:
    return json.dumps(
        {
            "result": {
                "status": status,
                "optimizer_status": optimizer_status,
                "config": {"params": {"vectors": {"size": size, "distance": "Cosine"}}},
                "payload_schema": {field: {"data_type": kind} for field in fields},
            }
        }
    ).encode()


class CollectionTests(unittest.TestCase):
    def setUp(self) -> None:
        secrets = {"qdrant_admin": ADMIN, "qdrant_reader": READER}
        self.secret = self.enterContext(patch.object(qdrant, "secret", side_effect=secrets.get))
        self.conn = self.enterContext(patch.object(qdrant, "HTTPConnection")).return_value

    def responses(self, *responses: int | bytes) -> None:
        self.conn.getresponse.side_effect = [
            Mock(status=200, read=Mock(return_value=r))
            if isinstance(r, bytes)
            else Mock(status=r, read=Mock(return_value=b""))
            for r in responses
        ]

    def test_init_creates_missing_collection_and_resumes_partial_schema(self) -> None:
        self.responses(
            b"ok",
            401,
            NO_ALIASES,
            404,
            schema(fields=FIELDS[:-1]),
            *([b"{}"] * 6),
            schema(),
            403,
            schema(),
            403,
        )
        qdrant.run("init", COLLECTIONS)
        writes = [
            (path, json.loads(body))
            for (method, path, body, headers), _ in self.conn.request.call_args_list
            if method == "PUT" and headers["api-key"] == ADMIN
        ]
        self.assertEqual(
            writes[0],
            ("/collections/quiz_team_v1", {"vectors": {"size": 384, "distance": "Cosine"}}),
        )
        self.assertEqual(
            writes[1:],
            [
                (
                    f"/collections/quiz_{scope}_v1/index?wait=true",
                    {"field_name": field, "field_schema": "keyword"},
                )
                for scope, fields in (("team", FIELDS), ("full", ("chunk_id",)))
                for field in fields
            ],
        )

    def test_repeat_init_and_check_do_not_reprovision(self) -> None:
        for mode in ("init", "check"):
            with self.subTest(mode=mode):
                self.conn.reset_mock()
                self.secret.reset_mock()
                initial = [schema(), schema()] if mode == "init" else [b"{}"]
                self.responses(
                    b"ok",
                    403,
                    NO_ALIASES,
                    *initial,
                    schema(status="yellow"),
                    403,
                    schema(status="grey"),
                    403,
                )
                qdrant.run(mode, COLLECTIONS)
                for (method, path, body, headers), _ in self.conn.request.call_args_list:
                    if method != "GET":
                        self.assertEqual(method, "PUT")
                        self.assertTrue(path.endswith("/points"))
                        self.assertEqual(json.loads(body), {"points": []})
                        self.assertEqual(headers["api-key"], READER)

    def test_check_validates_admin_key_without_writing(self) -> None:
        self.responses(b"ok", 401, NO_ALIASES, 403)
        with self.assertRaisesRegex(qdrant.CheckFailed, "GET /collections returned HTTP 403"):
            qdrant.run("check", COLLECTIONS)
        self.assertEqual(self.conn.request.call_args.args[3]["api-key"], ADMIN)

    def test_admin_key_must_differ_from_reader(self) -> None:
        self.secret.side_effect = lambda _: READER
        self.responses(b"ok", 401, NO_ALIASES)
        with self.assertRaisesRegex(qdrant.CheckFailed, "keys must differ"):
            qdrant.run("check", COLLECTIONS)

    def test_health_errors_are_rejected_without_printing_qdrant_diagnostics(self) -> None:
        for data in (
            schema(status="red"),
            schema(status="green", optimizer_status={"error": ADMIN}),
        ):
            with self.subTest(data=data):
                self.responses(b"ok", 401, NO_ALIASES, 200, data)
                with self.assertRaisesRegex(qdrant.CheckFailed, "unhealthy") as error:
                    qdrant.run("check", COLLECTIONS)
                self.assertNotIn(ADMIN, str(error.exception))

    def test_schema_drift_blocks_all_writes(self) -> None:
        for data in (schema(size=768), schema(kind="integer")):
            with self.subTest(data=data), self.assertRaises(qdrant.CheckFailed):
                self.responses(b"ok", 401, NO_ALIASES, 404, data)
                qdrant.run("init", COLLECTIONS)
        self.assertTrue(all(call.args[0] == "GET" for call in self.conn.request.call_args_list))

    def test_unprotected_incomplete_or_writable_reader_is_rejected(self) -> None:
        for replies in (
            (503,),
            (200, 200),
            (200, 401, 401),
            (200, 401, NO_ALIASES, 200, 404),
            (200, 403, NO_ALIASES, 200, schema(fields=())),
            (200, 403, NO_ALIASES, 200, schema(), 200),
        ):
            with self.subTest(replies=replies), self.assertRaises(qdrant.CheckFailed):
                self.responses(*replies)
                qdrant.run("check", COLLECTIONS)

    def test_alias_cannot_collapse_projections(self) -> None:
        alias = {"alias_name": "quiz_team_v1", "collection_name": "quiz_full_v1"}
        self.responses(b"ok", 401, json.dumps({"result": {"aliases": [alias]}}).encode())
        with self.assertRaisesRegex(qdrant.CheckFailed, "physical collections"):
            qdrant.run("init", COLLECTIONS)
        self.secret.assert_called_once_with("qdrant_reader")

    def test_redirect_is_never_followed_or_echoed(self) -> None:
        self.responses(b"ok", 403, 307)
        errors = io.StringIO()
        with patch("sys.argv", ["bootstrap.py", "check"]), redirect_stderr(errors):
            self.assertEqual(qdrant.main(), 1)
        self.assertEqual(self.conn.request.call_count, 3)
        self.assertEqual(self.conn.close.call_count, 3)
        self.assertNotIn(READER, errors.getvalue())
        self.assertIn("307", errors.getvalue())
