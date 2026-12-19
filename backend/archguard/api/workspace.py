"""Authenticated UI metadata. Drafts are visible only to project curators."""

from pathlib import PurePosixPath
from typing import Any

from archguard.ingest.database import Database
from archguard.ingest.models import digest
from archguard.projects import registry
from archguard.projects.package import EXTRACTORS, Project

from .access import Fault, Principal


def sources(project: Project, scope: str) -> list[dict[str, str]]:
    return [
        {
            "id": key,
            "name": source["title"],
            "format": source["extractor"].split(".")[1].upper(),
            "role": EXTRACTORS[source["extractor"]],
            "scope": source["scope"],
            "file": PurePosixPath(source["file"]).name,
        }
        for key, source in project.visible(scope).items()
    ]


def _revisions(db: Database, project: Project) -> dict[str, int]:
    rows = db.execute(
        """
        SELECT s.label,d.doc_key,d.sha256,max(d.revision) FROM document d
        JOIN scope s ON s.id=d.scope_id AND s.project_id=d.project_id
        WHERE d.project_id=%s GROUP BY 1,2,3
    """,
        (project.project_id,),
    ).fetchall()
    result = {}
    for key, source in project.sources.items():
        versions = {sha: n for scope, k, sha, n in rows if scope == source["scope"] and k == key}
        result[key] = versions.get(project.hashes[key], max(versions.values(), default=0) + 1)
    return result


def read(db: Database, actor: Principal, *, legacy: bool = False) -> dict[str, Any]:
    actor.require("review")
    row = db.execute(
        """
        SELECT pr.revision,p.active_snapshot_id FROM project p
        LEFT JOIN snapshot_projection sp ON sp.project_id=p.id
            AND sp.snapshot_id=p.active_snapshot_id AND sp.scope_id=%s
        LEFT JOIN projection pr ON pr.id=sp.projection_id AND pr.project_id=p.id
        WHERE p.id=%s
    """,
        (actor.scope_id, actor.project_id),
    ).fetchone()
    if row is None or (row[0] is None and row[1] is not None):
        raise Fault(503, "UNAVAILABLE")
    revision, snapshot = row
    actions = ["review"]
    if actor.scope == "FULL":
        actions.extend(sorted(actor.capabilities & {"import", "publish"}))
    data: dict[str, Any] = dict(
        project_id=actor.project_id,
        scope=actor.scope,
        capabilities=actions,
        access_tag=digest(
            [actor.project_id, str(actor.subject_id), str(actor.scope_id), actor.epoch, actions]
        ),
        revision=revision,
    )
    if "publish" in actions:
        data["active_snapshot_id"] = str(snapshot) if snapshot else None
    if legacy:
        return data
    active = registry.read(db, actor.project_id, snapshot=snapshot, draft=snapshot is None)
    data.update(
        display_name=active.config["display_name"],
        base_sha=active.base_sha if snapshot else None,
        sources=sources(active, actor.scope) if snapshot else [],
    )
    if "publish" in actions:
        draft = registry.read(db, actor.project_id, draft=True)
        revisions = _revisions(db, draft)
        data["draft"] = {
            "version": draft.version,
            "sources": [
                {**doc, "revision": revisions[doc["id"]]} for doc in sources(draft, actor.scope)
            ],
        }
    return data


def examples(project: Project, *, legacy: bool = False) -> dict[str, list[dict[str, Any]]]:
    catalog = project.config.get("catalog", {})
    return {
        "examples": [
            {"id": key, "request": request, **({} if legacy else catalog.get(key, {}))}
            for key, request in sorted(project.examples.items())
        ]
    }
