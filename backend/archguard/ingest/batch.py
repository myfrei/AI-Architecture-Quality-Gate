"""The untrusted decoder cannot choose scopes, object paths, policy or actor."""

import base64
import hashlib
import os
import re
import tempfile
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any

from archguard.projects.package import EXTRACTORS, Project, effective

from .config import MAX_BYTES, MAX_FACTS, MODEL_VERSION, ROUTE_SOURCES, SOURCES
from .models import Candidate, digest

OBJECTS = Path("/objects")
PNG = b"\x89PNG\r\n\x1a\n"


class Rejected(ValueError):
    """Fixed, safe operator-facing error code."""


def verify_object(key: str, root: Path = OBJECTS) -> None:
    if not re.fullmatch("[0-9a-f]{64}", key):
        raise Rejected("INVALID_OBJECT_KEY")
    path = root / key
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= MAX_BYTES:
        raise Rejected("INVALID_OBJECT")
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != key:
            raise Rejected("OBJECT_CHECKSUM_MISMATCH")


def store(raw: bytes, root: Path = OBJECTS) -> str:
    if not 0 < len(raw) <= MAX_BYTES:
        raise Rejected("INVALID_OBJECT_SIZE")
    key = hashlib.sha256(raw).hexdigest()
    with tempfile.NamedTemporaryFile(dir=root) as temp:
        temp.write(raw)
        temp.flush()
        os.fsync(temp.fileno())
        try:
            os.link(temp.name, root / key)
        except FileExistsError:
            verify_object(key, root)
    return key


def candidate(value: dict[str, Any], key: str) -> Candidate:
    fact = Candidate(
        **{
            **value,
            "bbox": tuple(value["bbox"]),
            "cells": tuple(tuple(box) for box in value["cells"]),
        }
    )
    boxes = {"adr-cdc": 0, "connector-table": 4, "delivery-flow": 2, "ownership": 4, "sockets": 0}
    if key == "sockets" and fact.subject != "WS-01":
        raise Rejected("INVALID_SOURCE_FACT")
    if fact.predicate != SOURCES[key][1] or len(fact.cells) != boxes[key]:
        raise Rejected("INVALID_SOURCE_FACT")
    return fact


def prepare_document(
    key: str,
    revision: int,
    raw: bytes,
    extracted: dict[str, Any],
    *,
    root: Path = OBJECTS,
    scope: str | None = None,
    before_store: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Accept only a bounded set of candidates tied to this exact uploaded object."""
    warnings = extracted["warnings"]
    candidates = extracted["candidates"]
    if (
        key not in SOURCES
        or type(revision) is not int
        or not 1 <= revision <= 2147483647
        or not isinstance(warnings, list)
        or len(warnings) > 32
        or not all(re.fullmatch("[A-Z_]{1,64}", s) for s in warnings)
        or not isinstance(candidates, list)
        or len(candidates) > MAX_FACTS
    ):
        raise Rejected("INVALID_SOURCE_METADATA")
    if (
        not 0 < len(raw) <= MAX_BYTES
        or not raw.startswith((PNG, b"%PDF-"))
        or hashlib.sha256(raw).hexdigest() != extracted["sha256"]
    ):
        raise Rejected("INVALID_SOURCE_HASH")
    crops = []
    budget = MAX_BYTES
    for row in candidates:
        fact = candidate(row["fact"], key)
        crop = base64.b64decode(row["crop"], validate=True)
        budget -= len(crop)
        if budget < 0 or not crop.startswith(PNG):
            raise Rejected("INVALID_EVIDENCE")
        crops.append((fact, crop))
    if before_store is not None:
        before_store()
    rows = [{"fact": asdict(fact), "crop_hash": store(crop, root)} for fact, crop in crops]
    return {
        "revision": revision,
        "sha256": store(raw, root),
        "scope": scope if scope else SOURCES[key][0],
        "rows": rows,
        "warnings": warnings,
    }


def make_batch(
    entries: list[dict[str, Any]], project: Project, root: Path = OBJECTS
) -> dict[str, Any]:
    keys = {e["key"] for e in entries}
    if len(entries) != len(keys) or keys != project.sources.keys():
        raise Rejected("INVALID_SOURCE_SET")
    docs = {}
    count = 0
    for entry in entries:
        key = entry["key"]
        count += len(entry["candidates"])
        if count > MAX_FACTS:
            raise Rejected("INVALID_EVIDENCE")
        raw = base64.b64decode(entry["source"], validate=True)
        source = project.sources[key]
        role = EXTRACTORS[source["extractor"]]
        docs[key] = prepare_document(
            role, entry["revision"], raw, entry, root=root, scope=source["scope"]
        )
        if role in ROUTE_SOURCES and entry.get("complete") is True:
            docs[key]["complete"] = True
    return manifest(project, docs)


def manifest(project: Project, docs: dict[str, Any]) -> dict[str, Any]:
    return {
        "documents": docs,
        "policy": project.policy,
        "model": MODEL_VERSION,
        "package": project.version,
    }


def validate(batch: dict[str, Any], project: Project, root: Path = OBJECTS) -> None:
    docs = batch["documents"]
    rule = project.policy
    if batch != manifest(project, docs) or docs.keys() != project.sources.keys():
        raise Rejected("STALE_BATCH")
    count = 0
    for key, doc in docs.items():
        source = project.sources[key]
        role = EXTRACTORS[source["extractor"]]
        fields = {"revision", "scope", "sha256", "warnings", "rows"}
        if role in ROUTE_SOURCES and doc.get("complete") is True:
            fields.add("complete")
        if (
            doc.keys() != fields
            or type(doc["revision"]) is not int
            or doc["revision"] <= 0
            or doc["scope"] != source["scope"]
            or doc["sha256"] != project.hashes[key]
            or doc["warnings"] != []
            or not doc["rows"]
        ):
            raise Rejected("UNRESOLVED_SOURCE")
        verify_object(doc["sha256"], root)
        for row in doc["rows"]:
            count += 1
            if count > MAX_FACTS:
                raise Rejected("TOO_MANY_FACTS")
            candidate(row["fact"], role)
            verify_object(row["crop_hash"], root)
    roles = project.roles
    if "sockets" in roles and len(docs[roles["sockets"]]["rows"]) != 1:
        raise Rejected("POLICY_EVIDENCE_MISMATCH")
    if not rule:
        return
    name = roles["adr-cdc"]
    adr = docs[name]
    clause = candidate(adr["rows"][0]["fact"], "adr-cdc")
    point = re.match(r"(\d+)[.)]\s+Правило\s+", clause.text)
    if (
        len(adr["rows"]) != 1
        or point is None
        or clause.subject != "CDC-01"
        or clause.object != rule["connector"]
        or [clause.qualifier] != rule["allowed_tables"]
        or rule["source"] != f"{name}@{adr['revision']}#p{clause.page}.{point[1]}"
    ):
        raise Rejected("POLICY_EVIDENCE_MISMATCH")


def projection_manifest(
    batch: dict[str, Any], scope: str, project: Project
) -> tuple[str, dict[str, Any]]:
    if scope not in {"TEAM", "FULL"}:
        raise Rejected("INVALID_SCOPE")
    docs = {k: batch["documents"][k] for k in project.visible(scope) if k in batch["documents"]}
    revision = digest(
        {
            "scope": scope,
            "documents": docs,
            "model": MODEL_VERSION,
            "config": effective(project, scope),
        }
    )
    return revision, docs
