"""One bounded, non-streaming request to the private inference network."""

import asyncio
from typing import Any

import httpx

from archguard.json_input import STRICT_JSON

from .explanation import Prompt

_MAX_REPLY = 32 * 1024
_MAX_TOKENS = 384


def _content(raw: bytes) -> str | None:
    data = STRICT_JSON.decode(raw.decode("utf-8"))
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


async def _request(prompt: Prompt, timeout: float) -> str | None:
    payload: dict[str, Any] = {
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
    # Bound the entire call, including DNS, connect, headers and the last body byte.
    async with (
        asyncio.timeout(timeout),
        httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=timeout) as client,
        client.stream(
            "POST",
            "http://llm:8080/v1/chat/completions",
            json=payload,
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
        return _content(bytes(raw))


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
