import json
from typing import NoReturn


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON key")
    return result


def _reject_constant(_: str) -> NoReturn:
    raise ValueError("Invalid JSON constant")


STRICT_JSON = json.JSONDecoder(object_pairs_hook=_unique_object, parse_constant=_reject_constant)
