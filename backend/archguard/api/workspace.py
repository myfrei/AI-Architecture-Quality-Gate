"""Authenticated browser context and synthetic Quiz requests without expected outcomes."""

from typing import Any

from archguard.ingest.database import Database
from archguard.ingest.models import digest
from archguard.policy import InvalidInput, TrustedManifest
from archguard.policy.engine import verify_request

from .access import Fault, Principal


def read(db: Database, actor: Principal) -> dict[str, Any]:
    actor.require("review")
    # One statement pins the curator's compare-and-publish ID to the displayed revision.
    row = db.execute(
        """
        SELECT pr.revision, p.active_snapshot_id
        FROM project p
        LEFT JOIN snapshot_projection sp ON sp.project_id=p.id
            AND sp.snapshot_id=p.active_snapshot_id AND sp.scope_id=%s
        LEFT JOIN projection pr ON pr.id=sp.projection_id
        WHERE p.id='quiz'
        """,
        (actor.scope_id,),
    ).fetchone()
    if row is None or (row[0] is None and row[1] is not None):
        raise Fault(503, "UNAVAILABLE")
    revision, snapshot = row
    actions = ["review"]
    if actor.scope == "FULL":
        actions.extend(sorted(actor.capabilities & {"import", "publish"}))
    data: dict[str, Any] = {
        "project_id": "quiz",
        "scope": actor.scope,
        "capabilities": actions,
        # A regrant changes this marker even if the scope and actions are unchanged.
        # No credential or global snapshot identifier enters the marker.
        "access_tag": digest(
            ["quiz", str(actor.subject_id), str(actor.scope_id), actor.epoch, actions]
        ),
        "revision": revision,
    }
    if "publish" in actions:
        data["active_snapshot_id"] = str(snapshot) if snapshot else None
    return data


def examples(manifest: TrustedManifest, catalog: object) -> dict[str, list[dict[str, Any]]]:
    entries = []
    if not isinstance(catalog, dict) or len(catalog) != 15:
        raise Fault(503, "UNAVAILABLE")
    try:
        for prefix, count in (("P", 12), ("U", 3)):
            for number in range(1, count + 1):
                case = f"{prefix}{number:02d}"
                fields, _ = verify_request(manifest, catalog[case])
                entries.append({"id": case, "request": fields})
    except (InvalidInput, ValueError, KeyError):
        raise Fault(503, "UNAVAILABLE") from None
    return {"examples": entries}
