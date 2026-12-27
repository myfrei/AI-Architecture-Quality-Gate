"""One bounded, non-streaming request to the private inference network."""

import asyncio
import time
from typing import Any

import httpx

from archguard import telemetry
from archguard.json_input import STRICT_JSON

from .explanation import Prompt

_MAX_REPLY = 32 * 1024
_MAX_TOKENS = 384


def _record_tokens(data: dict[str, Any], elapsed: float) -> None:
    # Only the serving engine can isolate decoding from prefill and HTTP overhead.
    timings = data.get("timings")
    if isinstance(timings, dict):
        count = timings.get("predicted_n")
        ms = timings.get("predicted_ms")
        if (
            type(count) is int
            and 0 < count <= _MAX_TOKENS
            and (type(ms) is int or type(ms) is float)
            and 0.001 <= ms <= 30_000
        ):
            telemetry.tokens(count, ms / 1000, measured=True)
            return
    usage = data.get("usage")
    if isinstance(usage, dict):
        count = usage.get("completion_tokens")
        if type(count) is int and 0 < count <= _MAX_TOKENS and elapsed > 0:
            telemetry.tokens(count, elapsed, measured=False)


def _content(raw: bytes, elapsed: float) -> str | None:
    data = STRICT_JSON.decode(raw.decode("utf-8"))
    if not isinstance(data, dict):
        return None
    _record_tokens(data, elapsed)
    choices = data["choices"]
    if not isinstance(choices, list) or len(choices) != 1:
        return None
    choice = choices[0]
    message = choice["message"]
    if (
        choice["finish_reason"] != "stop"
        or message["role"] != "assistant"
        or message.get("tool_calls")
        or message.get("refusal")
    ):
        return None
    value = message["content"]
    return value if isinstance(value, str) else None


def payload(prompt: Prompt) -> dict[str, Any]:
    """The offline serving benchmark uses this exact request contract."""
    return {
        "model": "archguard",
        "messages": [
            {"role": "system", "content": prompt.system},
            {"role": "user", "content": prompt.user},
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "explanation", "schema": prompt.schema, "strict": True},
        },
        "max_tokens": _MAX_TOKENS,
        "temperature": 0,
        "stream": False,
    }


async def _request(prompt: Prompt, timeout: float) -> str | None:
    # Bound the entire call, including DNS, connect, headers and the last body byte.
    started = time.perf_counter()
    async with (
        asyncio.timeout(timeout),
        httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=timeout) as client,
        client.stream(
            "POST",
            "http://llm:8080/v1/chat/completions",
            json=payload(prompt),
            headers={"Accept-Encoding": "identity"},
        ) as response,
    ):
        if (
            response.status_code != 200
            or response.headers.get("content-encoding", "identity") != "identity"
        ):
            return None
        raw = bytearray()
        async for part in response.aiter_raw():
            if len(raw) + len(part) > _MAX_REPLY:
                return None
            raw.extend(part)
        return _content(bytes(raw), time.perf_counter() - started)


def generate(prompt: Prompt, timeout: float) -> str | None:
    if timeout <= 0:
        return None
    try:
        return asyncio.run(_request(prompt, min(timeout, 30.0)))
    except (
        httpx.HTTPError,
        OSError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        RecursionError,
    ):
        # The local server may be stopped or return malformed output. Never log the body.
        return None
