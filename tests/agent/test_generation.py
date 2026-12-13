"""Bounded private transport, including slow, incomplete and oversized replies."""

import asyncio
import json
import unittest
from unittest.mock import MagicMock, patch

from archguard.agent.explanation import Prompt

try:
    from archguard.agent import generation
except ModuleNotFoundError as exc:
    if exc.name != "httpx":
        raise
    raise unittest.SkipTest("Requires httpx in the agent image") from exc


class GenerationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.prompt = Prompt("system", "aliases", {"type": "object"})
        self.client = self.enterContext(patch("archguard.agent.generation.httpx.AsyncClient"))
        self.stream = MagicMock()
        self.client.return_value.__aenter__.return_value.stream = self.stream
        self.response = MagicMock()
        self.stream.return_value.__aenter__.return_value = self.response
        self.response.status_code = 200
        self.response.headers = {}

    def send(self, raw: bytes) -> str | None:
        self.response.aiter_raw.return_value.__aiter__.return_value = [raw[:4], raw[4:]]
        return generation.generate(self.prompt, 60)

    def reply(self, **fields: object) -> bytes:
        choice = {"finish_reason": "stop", "message": {"role": "assistant", "content": "{}"}}
        return json.dumps({"choices": [choice], **fields}).encode()

    def test_fixed_endpoint_schema_and_generation_limits(self) -> None:
        self.assertEqual(self.send(self.reply()), "{}")
        self.client.assert_called_once_with(trust_env=False, follow_redirects=False, timeout=30)
        self.assertEqual(
            self.stream.call_args.args, ("POST", "http://llm:8080/v1/chat/completions")
        )
        data = self.stream.call_args.kwargs["json"]
        self.assertEqual(data["max_tokens"], 384)
        self.assertEqual(data["response_format"]["json_schema"]["schema"], self.prompt.schema)
        self.assertEqual([m["content"] for m in data["messages"]], ["system", "aliases"])
        self.assertFalse(data["stream"])

    def test_decode_timing_takes_priority_over_total_request_time(self) -> None:
        reply = self.reply(
            timings={"predicted_n": 74, "predicted_ms": 1428.5, "prompt_ms": 1500},
            usage={"completion_tokens": 74, "total_tokens": 316},
        )
        with patch("archguard.agent.generation.telemetry.tokens") as tokens:
            self.assertEqual(self.send(reply), "{}")
            tokens.assert_called_once_with(74, 1.4285, measured=True)

    def test_usage_without_valid_decode_timing_measures_http_only(self) -> None:
        for timings in (None, {}, {"predicted_n": 10, "predicted_ms": True}):
            with (
                self.subTest(timings=timings),
                patch("archguard.agent.generation.telemetry.tokens") as tokens,
                patch.object(generation, "time") as clock,
            ):
                clock.perf_counter.side_effect = [20.0, 23.75]
                reply = self.reply(timings=timings, usage={"completion_tokens": 10})
                self.assertEqual(self.send(reply), "{}")
                tokens.assert_called_once_with(10, 3.75, measured=False)

    def test_bad_optional_stats_do_not_change_content_or_invent_tokens(self) -> None:
        with patch("archguard.agent.generation.telemetry.tokens") as tokens:
            for reply in (
                self.reply(),
                self.reply(timings=[], usage="invalid"),
                self.reply(timings={"predicted_n": True, "predicted_ms": 1}),
                self.reply(timings={"predicted_n": 1, "predicted_ms": 0}),
                self.reply(timings={"predicted_n": 1, "predicted_ms": 10**400}),
                self.reply(usage={"completion_tokens": -1}),
                self.reply(usage={"completion_tokens": 385}),
                self.reply(usage={"completion_tokens": True}),
                self.reply(usage={"completion_tokens": 3.5}),
            ):
                self.assertEqual(self.send(reply), "{}")
            tokens.assert_not_called()

    def test_incomplete_or_unexpected_replies_fall_back(self) -> None:
        for reason, extra in (
            ("length", {}),
            ("stop", {"tool_calls": [{}]}),
            ("stop", {"role": "user"}),
        ):
            reply = {
                "choices": [
                    {
                        "finish_reason": reason,
                        "message": {"role": "assistant", "content": "{}", **extra},
                    }
                ]
            }
            self.assertIsNone(self.send(json.dumps(reply).encode()))
        for raw in (b"[]", b"not-json", b'{"choices":[],"choices":[]}', b"a" * 32769):
            self.assertIsNone(self.send(raw))

    def test_no_retry_or_redirect(self) -> None:
        self.response.status_code = 307
        self.assertIsNone(self.send(b""))
        self.response.aiter_raw.assert_not_called()
        self.stream.assert_called_once()

    def test_timeout_covers_the_entire_stream(self) -> None:
        async def slow() -> None:
            await asyncio.sleep(10)

        self.stream.return_value.__aenter__.side_effect = slow
        self.assertIsNone(generation.generate(self.prompt, 0.02))
        self.stream.assert_called_once()
