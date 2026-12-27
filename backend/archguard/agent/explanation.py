"""Constrain the model to ordering verified claims and choosing supporting fact IDs."""

import json
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from archguard.json_input import STRICT_JSON
from archguard.policy.cdc import is_table_name
from archguard.policy.claims import RULES
from archguard.retrieval.changes import is_endpoint

# Do not truncate a proof to fit the generation budget of 384 tokens.
_MAX_CLAIMS = 6
_MAX_DRAFT = 4096
_SYSTEM = (
    "Составь объяснение для архитектора в JSON. Для каждой группы из groups выбери "
    "подходящий code из codes по смыслу фактов. В facts перечисли все ID этой группы "
    "ровно один раз. Сначала поставь наиболее важную группу и главный факт в ней. "
    "Используй каждую группу ровно один раз. Верни только объект с массивом explanation."
)


@dataclass(frozen=True, slots=True)
class Prompt:
    system: str
    user: str
    schema: dict[str, Any]


_FEEDBACK = "POSSIBLE_FEEDBACK"


@dataclass(frozen=True, slots=True)
class _Claim:
    finding: int
    code: str
    meaning: str
    refs: tuple[str, ...]
    change: str
    proof: str


def _plan(
    public: dict[str, Any], visible_roles: frozenset[str]
) -> tuple[dict[str, str], list[_Claim]]:
    """Rebuild the admissible proof sets from the authorized report, never from a draft."""
    findings = public["findings"]
    full = public["scope"] == "FULL"
    if (
        public["status"] != "DONE"
        or public["explanation_mode"] != "TEMPLATE"
        or public["scope"] not in ("FULL", "TEAM")
        or not 1 <= len(findings) <= _MAX_CLAIMS
        or (not full and "capture_cycle" in public)
    ):
        raise ValueError
    violation = any(item["outcome"] == "VIOLATION" for item in findings)
    has_path = any("path" in item for item in findings)
    if public["verdict"] != ("BLOCK" if violation else "REVIEW") or has_path != (
        public.get("capture_cycle") == "PRESENT"
    ):
        raise ValueError

    # Only catalog phrases enter the prompt. No filenames, excerpts, paths, IDs or reasons.
    facts: dict[str, str] = {}
    claims: list[_Claim] = []

    def fact(text: str) -> str:
        alias = f"f{len(facts) + 1}"
        facts[alias] = text
        return alias

    for index, item in enumerate(findings):
        sources = item["sources"]
        docs = {source["document"]: source for source in sources}
        if (
            len(docs) != len(sources)
            or len({source["id"] for source in sources}) != len(sources)
            or not docs.keys() <= visible_roles
        ):
            raise ValueError
        rule = None
        if item["outcome"] == "VIOLATION":
            rule = RULES[item["rule"]]
            source = docs[rule.document]
            page = source["page"]
            if type(page) is not int or page < 1:
                raise ValueError
            change = fact(rule.change)
            claims.append(
                _Claim(
                    index,
                    rule.code,
                    rule.meaning,
                    (change, fact(rule.proof)),
                    rule.change,
                    f"{rule.proof} Основание — {item['rule']}, стр. {page}.",
                )
            )
        elif item["outcome"] == "UNCERTAIN" and "path" in item and "rule" not in item:
            change = fact("Изменение создало новый маршрут доставки.")
        else:
            # Unsupported inputs and missing proofs keep the original REVIEW diagnostic.
            raise ValueError

        if "path" in item:
            path = item["path"]
            if (
                not full
                or (rule and rule.document != "adr-cdc")
                or not {"connector-table", "delivery-flow"} <= docs.keys()
                or len(path) != 5
                or path[0] != path[-1]
            ):
                raise ValueError
            subscribed = fact("Обработчик подписан на топик коннектора.")
            write = fact("Этот обработчик записывает данные в исходную таблицу.")
            claims.append(
                _Claim(
                    index,
                    _FEEDBACK,
                    "Риск повторной доставки по замкнутому пути",
                    (change, subscribed, write),
                    "Изменение замыкает путь доставки.",
                    "Подписчик пишет в исходную таблицу. Повторная доставка зависит от его логики.",
                )
            )
    if len(claims) > _MAX_CLAIMS:
        raise ValueError
    return facts, claims


def prepare(public: dict[str, Any], *, visible_roles: frozenset[str]) -> Prompt | None:
    try:
        facts, claims = _plan(public, visible_roles)
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        return None
    codes = {c.code: c.meaning for c in claims}
    sizes = [len(c.refs) for c in claims]
    item = {
        "type": "object",
        "properties": {
            "code": {"type": "string", "enum": list(codes)},
            "facts": {
                "type": "array",
                "items": {"type": "string", "enum": list(facts)},
                "minItems": min(sizes),
                "maxItems": max(sizes),
            },
        },
        "required": ["code", "facts"],
        "additionalProperties": False,
    }
    schema = {
        "type": "object",
        "properties": {
            "explanation": {
                "type": "array",
                "items": item,
                "minItems": len(claims),
                "maxItems": len(claims),
            },
        },
        "required": ["explanation"],
        "additionalProperties": False,
    }
    content = {"facts": facts, "groups": [c.refs for c in claims], "codes": codes}
    return Prompt(_SYSTEM, json.dumps(content, ensure_ascii=False, separators=(",", ":")), schema)


def render(
    public: dict[str, Any], draft: str | None, *, visible_roles: frozenset[str]
) -> dict[str, Any]:
    """Accept an exact permutation of all claims or return the entire original template."""
    if not isinstance(draft, str) or not 0 < len(draft) <= _MAX_DRAFT:
        return public
    try:
        _, claims = _plan(public, visible_roles)
        expected = {(c.code, frozenset(c.refs)): c for c in claims}
        data = STRICT_JSON.decode(draft)
        if not isinstance(data, dict) or data.keys() != {"explanation"}:
            return public
        entries = data["explanation"]
        if not isinstance(entries, list) or len(entries) != len(claims):
            return public
        reasons: list[list[str]] = [[] for _ in public["findings"]]
        for entry in entries:
            if not isinstance(entry, dict) or entry.keys() != {"code", "facts"}:
                return public
            refs = entry["facts"]
            if not isinstance(refs, list) or not all(isinstance(s, str) for s in refs):
                return public
            claim = expected.pop((entry["code"], frozenset(refs)))
            if len(refs) != len(claim.refs):
                return public
            # The first fact selects whether the change or the evidence takes precedence.
            pair = (claim.change, claim.proof)
            reasons[claim.finding].extend(pair if refs[0] == claim.refs[0] else reversed(pair))
        if expected:
            return public
        result = deepcopy(public)
        for finding, parts in zip(result["findings"], reasons, strict=True):
            text = " ".join(parts)
            if not 0 < len(text) <= 800 or text == finding["reason"]:
                return public
            finding["reason"] = text
        result["explanation_mode"] = "MODEL"
        return result
    except (AttributeError, IndexError, KeyError, RecursionError, TypeError, ValueError):
        return public


def with_context(public: dict[str, Any], raw: dict[str, Any]) -> dict[str, Any]:
    """Bind the target and page after guard. Neither value comes from the model."""
    result = deepcopy(public)
    for item, checked in zip(result["findings"], raw["findings"], strict=True):
        if item["outcome"] != "VIOLATION":
            continue
        key = item["rule"]
        if any(item[k] != checked[k] for k in ("file", "line", "rule", "outcome")):
            raise ValueError("INVALID_REPORT")
        rule = RULES[key]
        source = next(s for s in item["sources"] if s["document"] == rule.document)
        citation = f"Основание — {key}, стр. {source['page']}."
        text = item["reason"]
        if key == "WS-01":
            target = checked.get("route")
            allowed = public["scope"] == "FULL" and is_endpoint(target)
        else:
            target = checked.get("table")
            allowed = isinstance(target, str) and len(target) <= 128 and is_table_name(target)
        if allowed:
            phrase = rule.named_change.format(target=target)
            if result["explanation_mode"] == "MODEL":
                text = text.replace(rule.change, phrase, 1)
            elif key == "CDC-01":
                text = f"Таблица {target} добавлена в захват, но её нет в разрешённом списке."
                if "path" in item:
                    text += " Данные возвращаются в исходную таблицу. Повторная доставка зависит от логики подписчика."
        if citation not in text:
            text = f"{text} {citation}"
        if len(text) <= 800:
            item["reason"] = text
    return result
