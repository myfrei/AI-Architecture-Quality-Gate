"""Provision and verify the registered project vector projections."""

import argparse
import json
import re
import sys
from http.client import HTTPConnection, HTTPException
from pathlib import Path

VECTORS = {"size": 384, "distance": "Cosine"}
INDEXES = ("project_id", "scope_id", "projection_id", "chunk_id")
MAX_RESPONSE = 256 * 1024


class CheckFailed(Exception):
    """Only locally generated messages may be printed by the CLI."""


def secret(name: str) -> str:
    value = (Path("/run/secrets") / name).read_bytes().removesuffix(b"\n")
    if not re.fullmatch(rb"[0-9a-fA-F]{32,256}", value):
        raise CheckFailed(f"invalid secret format for {name}")
    return value.decode("ascii")


def request(
    path: str,
    key: str | None,
    body: dict[str, object] | None = None,
    *,
    expected: tuple[int, ...] = (200,),
) -> bytes | None:
    method = "GET" if body is None else "PUT"
    headers = {"Content-Type": "application/json"}
    if key is not None:
        headers["api-key"] = key
    # A direct connection ignores host proxy settings and never follows redirects.
    conn = HTTPConnection("qdrant", 6333, timeout=10)
    try:
        conn.request(method, path, None if body is None else json.dumps(body), headers)
        response = conn.getresponse()
        if response.status not in expected:
            raise CheckFailed(f"{method} {path} returned HTTP {response.status}")
        if response.status != 200:
            return None
        data = response.read(MAX_RESPONSE + 1)
        if len(data) > MAX_RESPONSE:
            raise CheckFailed("oversized Qdrant response")
        return data
    finally:
        conn.close()


def missing_indexes(name: str, key: str) -> tuple[str, ...] | None:
    raw = request(f"/collections/{name}", key, expected=(200, 404))
    if raw is None:
        return None
    result = json.loads(raw)["result"]
    if result["status"] not in ("green", "yellow", "grey"):
        raise CheckFailed(f"unhealthy collection {name}")
    if result["optimizer_status"] != "ok":
        raise CheckFailed(f"unhealthy optimizer in {name}")
    params = result["config"]["params"]
    vectors = params["vectors"]
    if (
        not isinstance(vectors, dict)
        or any(vectors.get(k) != v for k, v in VECTORS.items())
        or params.get("sparse_vectors")
        or vectors.get("multivector_config")
        or vectors.get("datatype") not in (None, "float32")
    ):
        raise CheckFailed(f"incompatible vector schema in {name}")
    fields = result["payload_schema"]
    if not isinstance(fields, dict):
        raise CheckFailed(f"invalid payload schema in {name}")
    for field in INDEXES:
        if field in fields and fields[field]["data_type"] != "keyword":
            raise CheckFailed(f"incompatible index {name}.{field}")
    return tuple(field for field in INDEXES if field not in fields)


def provision(admin: str, collections: tuple[str, ...]) -> None:
    # Validate both projections before altering either. Interrupted builds can be resumed.
    plan = {name: missing_indexes(name, admin) for name in collections}
    for name, missing in plan.items():
        path = f"/collections/{name}"
        if missing is None:
            request(path, admin, {"vectors": VECTORS})
            missing = INDEXES
        for field in missing:
            request(
                f"{path}/index?wait=true",
                admin,
                {"field_name": field, "field_schema": "keyword"},
            )


def run(mode: str, collections: tuple[str, ...]) -> None:
    if any(not re.fullmatch(r"[a-z0-9_]{1,80}", name) for name in collections):
        raise CheckFailed("invalid collection name")
    reader = secret("qdrant_reader")
    request("/readyz", None)
    request("/collections", None, expected=(401, 403))
    aliases = json.loads(request("/aliases", reader) or b"")["result"]["aliases"]
    if not isinstance(aliases, list) or any(row["alias_name"] in collections for row in aliases):
        raise CheckFailed("projection names must refer to physical collections")
    admin = secret("qdrant_admin")
    if admin == reader:
        raise CheckFailed("admin and reader keys must differ")
    if mode == "init":
        provision(admin, collections)
    else:
        request("/collections", admin)
    for name in collections:
        if missing_indexes(name, reader) != ():
            raise CheckFailed(f"incomplete collection {name}")
        # No point IDs or vectors are submitted, even for a misconfigured writer key.
        request(f"/collections/{name}/points", reader, {"points": []}, expected=(403,))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("init", "check"))
    parser.add_argument("names", nargs="*")
    args = parser.parse_args()
    try:
        run(args.mode, tuple(args.names))
    except CheckFailed as exc:
        print(f"Qdrant: {exc}", file=sys.stderr)
        return 1
    except (HTTPException, OSError, ValueError, TypeError, KeyError, RecursionError):
        print("Qdrant: connection, secret or response error", file=sys.stderr)
        return 1
    print("Qdrant: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
