"""HTTP boundary. No request-derived identity, raw decoder errors or internal reports."""

import asyncio
import hashlib
import os
import re
import time
from collections.abc import AsyncIterator, Callable
from threading import BoundedSemaphore
from typing import Any, TypeVar
from uuid import UUID, uuid4

import psycopg
from fastapi import FastAPI, Request
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.types import Message

from archguard import telemetry
from archguard.ingest.batch import OBJECTS, PNG, Rejected
from archguard.ingest.config import MAX_BYTES
from archguard.ingest.database import Database, connect
from archguard.json_input import STRICT_JSON
from archguard.policy import InvalidInput
from archguard.projects import registry
from archguard.projects.package import EXTRACTORS, ID

from . import decoder, imports, reviews, workspace
from .access import Fault, Principal, authenticate, projects, token_digest

app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None, redirect_slashes=False)
_MAX_JSON = 512 * 1024
_MAX_FORM = MAX_BYTES + 65536
T = TypeVar("T")
_STREAMS = BoundedSemaphore(8)
_STAGES = frozenset({"authorize", "retrieve", "graph", "decide", "explain", "guard"})


def _uuid(text: str) -> UUID:
    try:
        uid = UUID(text)
        if str(uid) != text.lower():
            raise ValueError
        return uid
    except ValueError:
        raise Fault(404, "NOT_FOUND") from None


def _actor(digest: str, project_id: str) -> Principal:
    with connect("api") as db, db.transaction():
        return authenticate(db, digest, project_id)


def _authorized(
    request: Request, action: Callable[[Database, Principal], T], *, audit: bool = True
) -> T:
    with connect("api") as db, db.transaction():
        actor = authenticate(db, request.state.digest, request.state.actor.project_id)
        if actor != request.state.actor:
            raise Fault(404, "NOT_FOUND")
        response = action(db, actor)
        if not audit:
            return response
        db.execute(
            """
            INSERT INTO audit_event(project_id,actor_ref,action,trace_id)
            VALUES (%s,%s,%s,%s)
        """,
            (
                actor.project_id,
                actor.subject_id,
                request.scope["endpoint"].__name__,
                request.state.trace_id,
            ),
        )
        return response


def _record_denial(actor: Principal, trace_id: str) -> None:
    # The transaction for the denied operation has already rolled back. Store no resource ID.
    try:
        with connect("api") as db:
            db.execute(
                """INSERT INTO audit_event(project_id,actor_ref,action,trace_id)
                   VALUES (%s,%s,'access.denied',%s)""",
                (actor.project_id, actor.subject_id, trace_id),
            )
    except (OSError, psycopg.Error):
        # Audit availability must not change the public response to a denied read.
        return


def _failure(exc: Fault, request_id: str) -> Response:
    headers = {"WWW-Authenticate": "Bearer"} if exc.status == 401 else {}
    return JSONResponse(
        {"code": exc.code, "request_id": request_id}, status_code=exc.status, headers=headers
    )


@app.middleware("http")
async def boundary(request: Request, call_next: Callable[..., Any]) -> Response:
    correlation = uuid4()
    request.state.trace_id = correlation.hex
    if request.method == "POST" and request.scope["path"].endswith("/reviews"):
        with telemetry.admission(correlation.int) as span:
            request.state.traceparent = span.parent
            response = await _dispatch(request, call_next, correlation)
            span.http_status(response.status_code)
            return response
    return await _dispatch(request, call_next, correlation)


async def _dispatch(request: Request, call_next: Callable[..., Any], correlation: UUID) -> Response:
    request_id = str(correlation)
    try:
        digest = token_digest(request.headers.getlist("authorization"))
        request.state.digest = digest
        if request.scope["path"] != "/v2/projects":
            route = re.match(r"/v2/projects/(" + ID + r")/", request.scope["path"])
            request.state.legacy = request.scope["path"].startswith("/v1/")
            project_id = (
                route[1]
                if route
                else os.getenv("ARCHGUARD_V1_PROJECT", "")
                if request.state.legacy
                else ""
            )
            if not re.fullmatch(ID, project_id):
                raise Fault(404, "NOT_FOUND")
            request.state.actor = await run_in_threadpool(_actor, digest, project_id)
        response: Response = await call_next(request)
        if response.status_code in {404, 405}:
            response = _failure(Fault(404, "NOT_FOUND"), request_id)
    except Fault as exc:
        response = _failure(exc, request_id)
    except (InvalidInput, Rejected, HTTPException):
        response = _failure(Fault(422, "INVALID_INPUT"), request_id)
    except Exception:
        # Never log bearer tokens, raw SQL, document text or untrusted parser exceptions.
        response = _failure(Fault(503, "UNAVAILABLE"), request_id)
    if response.status_code == 404 and hasattr(request.state, "actor"):
        await run_in_threadpool(_record_denial, request.state.actor, correlation.hex)
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Request-ID"] = request_id
    return response


async def _body(request: Request, limit: int, media: str) -> bytes:
    content = request.headers.getlist("content-type")
    if len(content) != 1 or content[0].partition(";")[0].strip().lower() != media:
        raise Fault(422, "INVALID_INPUT")
    data = bytearray()
    async for block in request.stream():
        if len(data) + len(block) > limit:
            raise Fault(413, "REJECTED")
        data.extend(block)
    return bytes(data)


async def _json(request: Request) -> dict[str, Any]:
    raw = await _body(request, _MAX_JSON, "application/json")
    try:
        data = STRICT_JSON.decode(raw.decode())
        if not isinstance(data, dict):
            raise ValueError
        return data
    except (ValueError, RecursionError):
        raise Fault(422, "INVALID_INPUT") from None


def _project(request: Request, body: dict[str, Any]) -> None:
    if not isinstance(body.get("project_id"), str):
        raise Fault(422, "INVALID_INPUT")
    if body["project_id"] != request.state.actor.project_id:
        raise Fault(404, "NOT_FOUND")


@app.get("/v2/projects")
def get_projects(request: Request) -> Response:
    with connect("api") as db, db.transaction():
        return JSONResponse({"projects": projects(db, request.state.digest)})


@app.get("/v2/projects/{project_id}/workspace")
@app.get("/v1/workspace")
async def get_workspace(request: Request) -> Response:
    def read(db: Database, actor: Principal) -> Response:
        return JSONResponse(workspace.read(db, actor, legacy=request.state.legacy))

    return await run_in_threadpool(_authorized, request, read)


@app.get("/v2/projects/{project_id}/examples")
@app.get("/v1/examples")
async def get_examples(request: Request) -> Response:
    def read(db: Database, actor: Principal) -> Response:
        actor.require("review")
        try:
            project = registry.read(db, actor.project_id)
        except registry.Unregistered as exc:
            if str(exc) != "NO_PACKAGE":
                raise
            return JSONResponse({"examples": []})
        return JSONResponse(workspace.examples(project, legacy=request.state.legacy))

    return await run_in_threadpool(_authorized, request, read)


@app.post("/v2/projects/{project_id}/reviews")
@app.post("/v1/reviews")
async def submit_review(request: Request) -> Response:
    keys = request.headers.getlist("idempotency-key")
    if len(keys) != 1 or not re.fullmatch(r"[!-~]{8,128}", keys[0]):
        raise Fault(422, "INVALID_INPUT")
    body = await _json(request)
    _project(request, body)

    def submit(db: Database, actor: Principal) -> Response:
        actor.require("review")
        status, data = reviews.submit(db, actor, keys[0], body, request.state.traceparent)
        return JSONResponse(data, status_code=status)

    return await run_in_threadpool(_authorized, request, submit)


@app.get("/v2/projects/{project_id}/reviews/{review_id}")
@app.get("/v1/reviews/{review_id}")
async def get_review(request: Request, review_id: str) -> Response:
    uid = _uuid(review_id)

    def read(db: Database, actor: Principal) -> Response:
        actor.require("review")
        return JSONResponse(reviews.get(db, actor, uid))

    return await run_in_threadpool(_authorized, request, read)


async def _events(
    request: Request,
    first: reviews.Progress,
    read: Callable[[Database, Principal], reviews.Progress],
) -> AsyncIterator[str]:
    # Never hold a DB transaction while waiting for a worker or a slow client.
    end = "event: end\ndata: recheck\n\n"
    if not _STREAMS.acquire(blocking=False):
        yield end
        return
    try:
        deadline = time.monotonic() + 22
        current = first
        attempt, sent = current.attempt, 0
        yield ": connected\n\n"
        while True:
            if current.attempt != attempt:
                attempt, sent = current.attempt, 0
            pending = current.stages[sent:]
            if len(current.stages) > 8 or not _STAGES.issuperset(pending):
                break
            if pending:
                yield "".join(f"event: stage\ndata: {stage}\n\n" for stage in pending)
                sent += len(pending)
            if current.finished or time.monotonic() >= deadline:
                break
            await asyncio.sleep(0.35)
            if await request.is_disconnected():
                return
            try:
                current = await run_in_threadpool(_authorized, request, read, audit=False)
            except Fault:
                await run_in_threadpool(_record_denial, request.state.actor, request.state.trace_id)
                break
            except (OSError, psycopg.Error):
                break
        yield end
    finally:
        _STREAMS.release()


@app.get("/v2/projects/{project_id}/reviews/{review_id}/events")
async def review_events(request: Request, review_id: str) -> Response:
    uid = _uuid(review_id)

    def read(db: Database, actor: Principal) -> reviews.Progress:
        return reviews.progress(db, actor, uid)

    first = await run_in_threadpool(_authorized, request, read)
    return StreamingResponse(
        _events(request, first, read),
        media_type="text/event-stream",
        headers={"X-Accel-Buffering": "no"},
    )


async def _upload(request: Request) -> tuple[str, str, int, bytes]:
    data = await _body(request, _MAX_FORM, "multipart/form-data")

    async def receive() -> Message:
        return {"type": "http.request", "body": data, "more_body": False}

    try:
        async with Request(request.scope, receive).form(
            max_files=1, max_fields=4, max_part_size=256
        ) as fields:
            if len(fields.multi_items()) != 5 or set(fields) != {
                "file",
                "project_id",
                "scope_id",
                "doc_key",
                "revision",
            }:
                raise ValueError
            _project(request, dict(fields))
            file, key, scope, revision = (
                fields[k] for k in ("file", "doc_key", "scope_id", "revision")
            )
            if (
                not isinstance(file, UploadFile)
                or not isinstance(key, str)
                or not re.fullmatch(ID, key)
                or not isinstance(scope, str)
                or not isinstance(revision, str)
                or not re.fullmatch("[1-9][0-9]{0,9}", revision)
                or int(revision) > 2147483647
            ):
                raise ValueError
            raw = await file.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                raise Fault(413, "REJECTED")
            if not raw.startswith((PNG, b"%PDF-")):
                raise ValueError
            return key, scope, int(revision), raw
    except Fault:
        raise
    except (HTTPException, ValueError, KeyError, UnicodeError):
        raise Fault(422, "INVALID_INPUT") from None


def _curator(actor: Principal, capability: str) -> None:
    actor.require(capability)
    if actor.scope != "FULL":
        raise Fault(404, "NOT_FOUND")


def _source(
    request: Request, key: str, scope: str | None, raw: bytes | None, version: object
) -> tuple[str, str, bytes]:
    with connect("api") as db, db.transaction():
        actor = authenticate(db, request.state.digest, request.state.actor.project_id)
        if actor != request.state.actor:
            raise Fault(404, "NOT_FOUND")
        _curator(actor, "import")
        p = registry.read(db, actor.project_id, draft=True)
        s = p.sources.get(key)
        if not s or (scope is not None and scope != s["scope"]):
            raise Fault(404, "NOT_FOUND")
        if raw is None:
            if p.version != version:
                raise Fault(409, "STALE")
            row = db.execute(
                "SELECT content FROM package_file WHERE project_id=%s AND version=%s AND source_key=%s",
                (actor.project_id, p.version, key),
            ).fetchone()
            if not row:
                raise Fault(503, "UNAVAILABLE")
            raw = bytes(row[0])
        if hashlib.sha256(raw).hexdigest() != p.hashes[key]:
            raise Fault(422, "INVALID_INPUT")
        return EXTRACTORS[s["extractor"]], s["scope"], raw


@app.post("/v2/projects/{project_id}/imports")
@app.post("/v1/imports")
async def submit_import(request: Request) -> Response:
    _curator(request.state.actor, "import")
    if request.headers.get("content-type", "").split(";")[0] == "application/json":
        body = await _json(request)
        _project(request, body)
        if (
            body.keys() != {"project_id", "doc_key", "revision", "version"}
            or not isinstance(body["doc_key"], str)
            or type(body["revision"]) is not int
        ):
            raise Fault(422, "INVALID_INPUT")
        key, revision = body["doc_key"], body["revision"]
        scope, raw, version = None, None, body["version"]
    else:
        key, scope, revision, raw = await _upload(request)
        version = None
    role, label, content = await run_in_threadpool(_source, request, key, scope, raw, version)
    extracted = await run_in_threadpool(decoder.decode, role, content)

    def submit(db: Database, actor: Principal) -> Response:
        _curator(actor, "import")
        result = imports.submit(db, actor, key, label, revision, content, extracted)
        return JSONResponse(result, status_code=202)

    return await run_in_threadpool(_authorized, request, submit)


@app.get("/v2/projects/{project_id}/imports/{import_id}")
@app.get("/v1/imports/{import_id}")
async def get_import(request: Request, import_id: str) -> Response:
    uid = _uuid(import_id)

    def read(db: Database, actor: Principal) -> Response:
        _curator(actor, "import")
        return JSONResponse(imports.get(db, actor, uid))

    return await run_in_threadpool(_authorized, request, read)


@app.post("/v2/projects/{project_id}/snapshots")
@app.post("/v1/snapshots")
async def publish_snapshot(request: Request) -> Response:
    _curator(request.state.actor, "publish")
    body = await _json(request)
    _project(request, body)

    def submit(db: Database, actor: Principal) -> Response:
        _curator(actor, "publish")
        if request.state.legacy and body.get("ruleset") == actor.project_id + "-v1":
            body["ruleset"] = registry.read(db, actor.project_id, draft=True).version
        return JSONResponse(imports.snapshot(db, actor, body), status_code=202)

    return await run_in_threadpool(_authorized, request, submit)


@app.get("/v2/projects/{project_id}/snapshots/{snapshot_id}")
@app.get("/v1/snapshots/{snapshot_id}")
async def get_snapshot(request: Request, snapshot_id: str) -> Response:
    uid = _uuid(snapshot_id)

    def read(db: Database, actor: Principal) -> Response:
        _curator(actor, "publish")
        return JSONResponse(imports.get_snapshot(db, actor, uid))

    return await run_in_threadpool(_authorized, request, read)


def crop(key: str) -> bytes:
    if not re.fullmatch("[0-9a-f]{64}", key):
        raise Fault(404, "NOT_FOUND")
    path = OBJECTS / key
    if path.is_symlink() or not path.is_file():
        raise Fault(404, "NOT_FOUND")
    with path.open("rb") as stream:
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES or not raw.startswith(PNG) or hashlib.sha256(raw).hexdigest() != key:
        raise Fault(404, "NOT_FOUND")
    return raw


@app.get("/v2/projects/{project_id}/evidence/{evidence_id}")
@app.get("/v1/evidence/{evidence_id}")
async def get_evidence(request: Request, evidence_id: str) -> Response:
    uid = _uuid(evidence_id)

    def read(db: Database, actor: Principal) -> Response:
        key = reviews.evidence(db, actor, uid)
        if key is None and actor.scope == "FULL" and "import" in actor.capabilities:
            key = imports.evidence(db, actor, uid)
        if key is None:
            raise Fault(404, "NOT_FOUND")
        return Response(crop(key), media_type="image/png")

    return await run_in_threadpool(_authorized, request, read)
