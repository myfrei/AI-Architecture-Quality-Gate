"""Exercise the same report boundary for model input, output and complete fallback."""

import json
import unittest
from copy import deepcopy
from dataclasses import replace
from typing import Any
from uuid import uuid4

from tests.api.test_reports import MANIFEST, _raw

from archguard.agent import explanation
from archguard.api.reports import report

_CDC = {"code": "CAPTURE_OUTSIDE_ALLOWLIST", "facts": ["f1", "f2"]}
_LOOP = {"code": "POSSIBLE_FEEDBACK", "facts": ["f1", "f3", "f4"]}


def _draft(*claims: object) -> str:
    return json.dumps({"explanation": claims})


def _public(case: str = "P01", scope: str = "FULL") -> dict[str, Any]:
    return report(uuid4(), _raw(case, scope), MANIFEST)


def _roles(public: dict[str, Any]) -> frozenset[str]:
    visible = MANIFEST.visible(public["scope"])
    return frozenset(role for role, key in MANIFEST.roles.items() if key in visible)


def prepare(public: dict[str, Any]) -> explanation.Prompt | None:
    return explanation.prepare(public, visible_roles=_roles(public))


def render(public: dict[str, Any], draft: str | None) -> dict[str, Any]:
    return explanation.render(public, draft, visible_roles=_roles(public))


class ExplanationTests(unittest.TestCase):
    def test_name_and_page_are_bound_only_after_validation(self) -> None:
        for case, target, key in (
            ("P01", "notification.delivery", "CDC-01"),
            ("P05", "notification.delivery", "DB-01"),
            ("P06", "quiz.attempt", "DB-01"),
            ("P09", "/status", "WS-01"),
            ("P10", "/updates", "WS-01"),
        ):
            raw = _raw(case, "FULL")
            public = report(uuid4(), raw, MANIFEST)
            prompt = prepare(public)
            assert prompt
            self.assertNotIn(target, prompt.user)
            _, claims = explanation._plan(public, _roles(public))
            good = _draft(*[{"code": c.code, "facts": list(reversed(c.refs))} for c in claims])
            for draft in (good, None, '{"private":"ignore"}'):
                rendered = render(public, draft)
                original = deepcopy(rendered)
                final = explanation.with_context(rendered, raw)
                self.assertEqual(rendered, original)
                self.assertEqual(final["verdict"], "BLOCK")
                self.assertEqual(
                    final["explanation_mode"], "MODEL" if draft == good else "TEMPLATE"
                )
                self.assertEqual(final["findings"][0]["sources"], public["findings"][0]["sources"])
                reason = final["findings"][0]["reason"]
                self.assertIn(target, reason)
                self.assertEqual(reason.count(f"{key}, стр. 1."), 1)
                self.assertNotIn("private", reason)

    def test_context_never_invents_a_hidden_target(self) -> None:
        raw = _raw("P09", "TEAM")
        raw["findings"][0]["route"] = "/restricted"
        public = report(uuid4(), raw, MANIFEST)
        self.assertEqual(explanation.with_context(public, raw), public)
        self.assertNotIn("/restricted", json.dumps(public))

    def test_team_socket_rule_depends_on_project_visibility(self) -> None:
        project = replace(MANIFEST, config=deepcopy(MANIFEST.config))
        project.sources["sockets"]["scope"] = "TEAM"
        project.validate()
        raw = {**_raw("P09", "FULL"), "scope": "TEAM", "context": []}
        with self.assertRaisesRegex(ValueError, "INVALID_REPORT"):
            report(uuid4(), raw, MANIFEST)
        public = report(uuid4(), raw, project)
        self.assertEqual(public["verdict"], "BLOCK")
        self.assertIn("WebSocket", public["findings"][0]["reason"])
        draft = _draft({"code": "BYPASS_GATEWAY", "facts": ["f1", "f2"]})
        self.assertIsNone(prepare(public))
        self.assertIs(render(public, draft), public)
        visible = frozenset({"sockets"})
        self.assertIsNotNone(explanation.prepare(public, visible_roles=visible))
        result = explanation.render(public, draft, visible_roles=visible)
        self.assertEqual(result["explanation_mode"], "MODEL")
        self.assertIn("WS-01", result["findings"][0]["reason"])

    def test_scoped_prompts_omit_free_text_and_reset_aliases_per_invocation(self) -> None:
        full = _public()
        first = prepare(full)
        assert first
        self.assertEqual(list(json.loads(first.user)["facts"]), ["f1", "f2", "f3", "f4"])
        full["findings"][0]["reason"] = "Untrusted document text"
        full["findings"][0]["path"][2] = "Untrusted topic"
        self.assertEqual(prepare(full), first)
        self.assertEqual(prepare(_public()), first)
        for value in (full["head_sha"], full["review_id"], full["revision"], "worker", "cdc/"):
            self.assertNotIn(value, str(first))
        team = prepare(_public(scope="TEAM"))
        assert team
        self.assertEqual(list(json.loads(team.user)["facts"]), ["f1", "f2"])
        for value in ("connector-table", "delivery-flow", "POSSIBLE_FEEDBACK", "f3", "worker"):
            self.assertNotIn(value, str(team))
        items = team.schema["properties"]["explanation"]
        self.assertEqual((items["minItems"], items["maxItems"]), (1, 1))
        self.assertFalse(items["items"]["additionalProperties"])
        self.assertEqual(items["items"]["properties"]["code"]["enum"], [_CDC["code"]])

    def test_priority_and_fact_order_change_only_server_rendered_reasons(self) -> None:
        public = _public()
        original = deepcopy(public)
        baseline = render(public, _draft(_CDC, _LOOP))
        priority = render(public, _draft(_LOOP, _CDC))
        evidence = render(public, _draft({**_CDC, "facts": ["f2", "f1"]}, _LOOP))
        reasons = set()
        for result in (baseline, priority, evidence):
            self.assertEqual(result["explanation_mode"], "MODEL")
            text = result["findings"][0]["reason"]
            self.assertIn("CDC-01", text)
            self.assertIn("Повторная доставка", text)
            reasons.add(text)
            result["explanation_mode"] = "TEMPLATE"
            result["findings"][0]["reason"] = original["findings"][0]["reason"]
            self.assertEqual(result, original)
        self.assertEqual(len(reasons), 3)
        self.assertEqual(public, original)

    def test_exact_grounds_required_for_each_public_finding(self) -> None:
        public = _public()
        original = deepcopy(public)
        for draft in (
            _draft(_CDC),
            _draft(_LOOP),
            _draft(_CDC, _CDC),
            _draft(_CDC, _LOOP, _CDC),
            _draft(_CDC, {**_LOOP, "text": "unsafe"}),
            _draft(_CDC, {**_LOOP, "code": "INVENTED"}),
            _draft(_CDC, {**_LOOP, "facts": ["f1", "f2", "f4"]}),
            _draft(_CDC, {**_LOOP, "facts": ["f1", "f3", "f4", "f4"]}),
            _draft(_CDC, {**_LOOP, "facts": ["f1", "f3", "f42"]}),
            _draft(_CDC, {**_LOOP, "facts": ["f1", 3, "f4"]}),
            _draft(_CDC, {**_LOOP, "facts": {"f1": 1, "f3": 3, "f4": 4}}),
            _draft({**_CDC, "code": _LOOP["code"]}, {**_LOOP, "code": _CDC["code"]}),
        ):
            with self.subTest(draft=draft):
                self.assertEqual(render(public, draft), original)
        self.assertEqual(public, original)

    def test_invalid_or_unavailable_model_keeps_template(self) -> None:
        public = _public()
        valid = _draft(_CDC, _LOOP)
        for draft in (
            None,
            "",
            "null",
            "[]",
            "not-json",
            "{}" + valid,
            valid + "\nunsafe",
            "[" * 1800,
            " " * 4096 + valid,
            valid.replace('"explanation":', '"explanation": [], "explanation":'),
            valid.replace('"code":', '"code":"bad","code":', 1),
            valid.replace("{", '{"verdict":"PASS",', 1),
            valid.replace('["f1", "f2"]', "NaN"),
        ):
            with self.subTest(sample=str(draft)[:32]):
                self.assertIs(render(public, draft), public)

    def test_no_generation_for_pass_missing_grounds_or_partial_coverage(self) -> None:
        for case in ("P03", "U01", "U02", "U03"):
            self.assertIsNone(prepare(_public(case)))
        self.assertIsNone(prepare(_public("P09", "TEAM")))
        incomplete = _public()
        incomplete["findings"].extend(_public("U02")["findings"])
        self.assertIsNone(prepare(incomplete))
        self.assertIs(render(incomplete, _draft(_CDC, _LOOP)), incomplete)
        oversized = _public()
        oversized["findings"] *= 4
        self.assertIsNone(prepare(oversized))

    def test_closed_claims_are_unavailable_without_both_graph_proofs_and_full_scope(self) -> None:
        team = _public("P01", "TEAM")
        self.assertIs(render(team, _draft(_CDC, _LOOP)), team)
        self.assertEqual(render(team, _draft(_CDC))["explanation_mode"], "MODEL")
        no_cycle = _public("P02")
        self.assertIs(render(no_cycle, _draft(_CDC, _LOOP)), no_cycle)
        self.assertEqual(render(no_cycle, _draft(_CDC))["explanation_mode"], "MODEL")
        for field, value in (("scope", "TEAM"), ("verdict", "PASS"), ("capture_cycle", "UNKNOWN")):
            self.assertIsNone(prepare({**_public(), field: value}))
        incomplete = _public()
        incomplete["findings"][0]["sources"].pop()
        self.assertIsNone(prepare(incomplete))
        self.assertIs(render(incomplete, _draft(_CDC, _LOOP)), incomplete)

    def test_disjoint_sql_and_socket_bindings_survive_reordering(self) -> None:
        public = _public("P05")
        public["findings"].extend(_public("P09")["findings"])
        sql = {"code": "CROSS_SERVICE_WRITE", "facts": ["f1", "f2"]}
        socket = {"code": "BYPASS_GATEWAY", "facts": ["f3", "f4"]}
        result = render(public, _draft(socket, sql))
        self.assertEqual(result["explanation_mode"], "MODEL")
        self.assertIn("DB-01", result["findings"][0]["reason"])
        self.assertIn("WS-01", result["findings"][1]["reason"])
        self.assertIs(render(public, _draft(sql, {**socket, "facts": sql["facts"]})), public)

    def test_confirmed_path_without_a_policy_violation_stays_review(self) -> None:
        public = _public()
        public["verdict"] = "REVIEW"
        finding = public["findings"][0]
        finding["outcome"] = "UNCERTAIN"
        del finding["rule"]
        finding["sources"] = [s for s in finding["sources"] if s["document"] != "adr-cdc"]
        prompt = prepare(public)
        assert prompt
        self.assertNotIn(_CDC["code"], json.loads(prompt.user)["codes"])
        rendered = render(public, _draft({**_LOOP, "facts": ["f1", "f2", "f3"]}))
        self.assertEqual(rendered["verdict"], "REVIEW")
        self.assertEqual(rendered["explanation_mode"], "MODEL")
        self.assertNotIn("CDC-01", rendered["findings"][0]["reason"])
        self.assertIs(render(public, _draft(_CDC, _LOOP)), public)
