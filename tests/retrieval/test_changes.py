import json
import unittest
from pathlib import Path

from archguard.policy.models import FileChange
from archguard.retrieval.changes import ServiceCheck, analyze_service

ACTORS = {"quiz": "quiz", "notification": "notification", "worker": "worker", "gateway": "gateway"}
OWNERS: dict[str, tuple[str, ...]] = {
    "quiz.attempt": ("quiz",),
    "notification.delivery": ("notification",),
}
SQL = "services/quiz/update.sql"
ROUTES = "services/worker/routes.json"
BASE_UPDATE = "UPDATE quiz.attempt SET score = 1"
BASE_ROUTES = '{"websocket":[]}'


def check(
    path: str,
    before: str,
    after: str,
    *,
    scope: str = "FULL",
    parser: str = "sql.update.v1",
    gateway: str | None = "gateway",
    actors: dict[str, str] = ACTORS,
    owners: dict[str, tuple[str, ...]] = OWNERS,
) -> ServiceCheck:
    change = FileChange(path, before, after, tuple(range(1, after.count("\n") + 2)), (1,))
    bindings = {
        f"services/{key}/{suffix}": (code, value)
        for key, value in actors.items()
        for suffix, code in (("update.sql", "DB-01"), ("routes.json", "WS-01"))
    }
    return analyze_service(
        change,
        binding=bindings.get(path),
        owners=owners,
        parser=parser,
        gateway=gateway,
        visible=scope == "FULL" or (scope == "TEAM" and path.endswith("/update.sql")),
    )


class ChangeTests(unittest.TestCase):
    def assert_uncertain(self, result: ServiceCheck) -> None:
        self.assertEqual(len(result.findings), 1)
        issue = result.findings[0]
        self.assertEqual(issue.outcome, "UNCERTAIN")
        self.assertIsNone(issue.rule)
        self.assertIsNone(issue.source)
        self.assertGreater(issue.line, 0)

    def test_quiz_service_examples(self) -> None:
        root = Path(__file__).resolve().parents[2] / "examples/quiz"
        base = json.loads((root / "quiz.json").read_text(encoding="utf-8"))["base_files"]
        cases = json.loads((root / "cases.json").read_text(encoding="utf-8"))
        count = 0
        for example in cases:
            path = example["file"]
            if not path.startswith("services/"):
                continue
            count += 1
            with self.subTest(case=example["id"]):
                result = check(path, base[path], example["after"])
                if example["verdict"] == "PASS":
                    self.assertFalse(result.findings)
                elif example["verdict"] == "REVIEW":
                    self.assert_uncertain(result)
                    continue
                else:
                    self.assertEqual(len(result.findings), 1)
                    finding = result.findings[0]
                    self.assertEqual(finding.outcome, "VIOLATION")
                    self.assertEqual(finding.rule, example["rule"])
                    self.assertEqual((finding.file, finding.line), (path, 1))
                    self.assertIsNone(finding.source)
                self.assertEqual(bool(result.owner_tables), path.endswith(".sql"))
                self.assertEqual(result.uses_socket_rule, path.endswith(".json"))
        self.assertEqual(count, 10)

    def test_directory_mapping_determines_actor(self) -> None:
        change = "UPDATE\n Notification.DELIVERY\n SET delivered = true;"
        for scope in ("TEAM", "FULL"):
            with self.subTest(scope=scope):
                result = check(SQL, BASE_UPDATE, change, scope=scope)
                self.assertEqual(result.owner_tables, ("notification.delivery",))
                self.assertEqual(result.findings[0].line, 2)
                self.assertEqual(result.findings[0].table, "notification.delivery")
                self.assertEqual(result.findings[0].rule, "DB-01")
        redirected = check(SQL, BASE_UPDATE, change, actors={"quiz": "notification"})
        self.assertFalse(redirected.findings)
        for mapping in ({}, {"quiz": ""}):
            self.assert_uncertain(check(SQL, BASE_UPDATE, change, actors=mapping))

    def test_unknown_or_conflicting_ownership(self) -> None:
        for assigned in ((), ("quiz", "notification"), ("",)):
            with self.subTest(assigned=assigned):
                result = check(
                    SQL,
                    BASE_UPDATE,
                    "UPDATE quiz.attempt SET score = 2",
                    owners={"quiz.attempt": assigned},
                )
                self.assert_uncertain(result)
                self.assertFalse(result.owner_tables)

    def test_existing_write_is_not_a_new_violation(self) -> None:
        before = "UPDATE notification.delivery SET delivered = true"
        after = "update notification.DELIVERY set delivered = false;"
        self.assertFalse(check(SQL, before, after).findings)
        self.assertFalse(check(SQL, before, BASE_UPDATE).findings)

    def test_v2_only_allows_one_literal_equality(self) -> None:
        before = BASE_UPDATE + " WHERE id=2"
        change = "UPDATE\n Notification.DELIVERY SET ok = true WHERE id = 'a''b';"
        self.assertEqual(check(SQL, before, change).findings[0].outcome, "UNCERTAIN")
        violation = check(SQL, before, change, parser="sql.update.v2").findings[0]
        self.assertEqual(
            (violation.outcome, violation.table, violation.line),
            ("VIOLATION", "notification.delivery", 2),
        )
        self.assertEqual(
            check(SQL, before, BASE_UPDATE + " WHERE id=3", parser="sql.update.v2").findings, ()
        )
        for clause in (
            "id = NULL",
            "id = other",
            "id = 2 AND active=true",
            "id IN (1,2)",
            "id=(SELECT id FROM a)",
            "id=1; DELETE FROM t",
            "id=2 -- comment",
            "id=1 RETURNING *",
        ):
            result = check(
                SQL, BASE_UPDATE, BASE_UPDATE + " WHERE " + clause, parser="sql.update.v2"
            )
            self.assertEqual(result.findings[0].outcome, "UNCERTAIN", clause)

    def test_single_literal_only(self) -> None:
        for literal in ("NULL", "false", "-2.5", "'it''s ok'", "'UPDATE elsewhere'"):
            with self.subTest(literal=literal):
                self.assertFalse(
                    check(SQL, BASE_UPDATE, f"UPDATE quiz.attempt SET score={literal};").findings
                )
        for sql in (
            "UPDATE attempt SET a = 1",
            'UPDATE "quiz".attempt SET a = 1',
            "UPDATE $TABLE SET a = 1",
            "UPDATE quiz.attempt SET a = '${VALUE}'",
            "UPDATE quiz.attempt SET a = 1 WHERE id = 2",
            "UPDATE quiz.attempt SET a = 1,b = 2",
            "UPDATE quiz.attempt SET a = upper('x')",
            "UPDATE quiz.attempt SET a = (SELECT score FROM x)",
            "UPDATE quiz.attempt SET a = 1; UPDATE quiz.attempt SET a = 2",
            "UPDATE quiz.attempt SET a = 0 -- comment",
            "CREATE TRIGGER watch BEFORE UPDATE ON quiz.attempt",
            "EXECUTE 'UPDATE quiz.attempt SET score=0'",
        ):
            with self.subTest(sql=sql):
                self.assert_uncertain(check(SQL, BASE_UPDATE, sql))
                self.assert_uncertain(check(SQL, sql, BASE_UPDATE))

    def test_routes_added_once_with_source_lines(self) -> None:
        before = '{"websocket":["/old","/removed"]}'
        after = r"""{
            "web\u0073ocket": [
                "/old",
                "\u002fstatus",
                "/status",
                "/v1/feed"
            ]
        }"""
        result = check(ROUTES, before, after)
        self.assertTrue(result.uses_socket_rule)
        self.assertEqual(
            [(issue.rule, issue.line) for issue in result.findings], [("WS-01", 4), ("WS-01", 6)]
        )
        self.assertIn("/status", result.findings[0].reason)
        self.assertIn("/v1/feed", result.findings[1].reason)
        self.assertFalse(check(ROUTES, before, '{"websocket":["/old"]}').findings)
        self.assertFalse(check(ROUTES, before, after, gateway="worker").findings)

    def test_team_route_response_is_independent_of_hidden_policy(self) -> None:
        baseline = check(ROUTES, BASE_ROUTES, '{"websocket":["/x"]}', scope="TEAM")
        self.assert_uncertain(baseline)
        self.assertEqual(
            baseline.findings[0].reason, "Для этого типа изменения требуется ревью архитектора"
        )
        self.assertFalse(baseline.uses_socket_rule)
        self.assertFalse(baseline.owner_tables)
        for gateway in ("worker", "hidden", None):
            other = check(ROUTES, "{}", "broken", scope="TEAM", gateway=gateway, actors={})
            self.assertEqual(baseline, other)

    def test_missing_gateway_or_invalid_routes(self) -> None:
        self.assert_uncertain(check(ROUTES, BASE_ROUTES, '{"websocket":["/x"]}', gateway=None))
        for invalid in (
            '{"websocket":["$ROUTE"]}',
            '{"websocket":["https://example.test"]}',
            '{"http":[]}',
            '{"websocket":["/../x"]}',
            '{"websocket":["/a//b"]}',
            '{"websocket":[], "websocket":["/x"]}',
            '{"websocket":[], "other":false}',
            '{"websocket":"inherit"}',
            '{"websocket":[null]}',
            '{"websocket":[NaN]}',
            '{"websocket":[{"path":"/status"}]}',
            '{"websocket":["/x",]}',
            "[]",
        ):
            with self.subTest(value=invalid):
                self.assert_uncertain(check(ROUTES, BASE_ROUTES, invalid))
                self.assert_uncertain(check(ROUTES, invalid, BASE_ROUTES))

    def test_mixed_routes_keep_confirmed_violations_and_uncertainty(self) -> None:
        result = check(ROUTES, BASE_ROUTES, '{"websocket":[\n  {"unknown":\n  true},\n  "/valid"]}')
        self.assertEqual(
            [(f.outcome, f.line) for f in result.findings], [("VIOLATION", 4), ("UNCERTAIN", 2)]
        )
        self.assertTrue(result.uses_socket_rule)

    def test_no_guessing_outside_supported_paths_or_scopes(self) -> None:
        for path in (
            "services/quiz/sub/update.sql",
            "services/quiz/script.sql",
            "other/worker/routes.json",
        ):
            self.assert_uncertain(check(path, BASE_UPDATE, BASE_UPDATE))
        self.assert_uncertain(check(SQL, BASE_UPDATE, BASE_UPDATE, scope="OTHER"))
