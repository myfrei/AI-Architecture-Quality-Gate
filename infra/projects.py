"""Offline administration of ArchGuard project packages."""

import argparse
import base64
import difflib
import hashlib
import json
import os
import re
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT)]
from infra.stack import INFRA, StackError, check_secrets  # noqa: E402

from archguard.policy import manifest_sha  # noqa: E402
from archguard.policy.engine import verify_request  # noqa: E402
from archguard.projects.package import ID, Project, load  # noqa: E402


def _compose(stack: str, command: list[str], sql: str = "") -> str:
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,47}", stack):
        raise ValueError("INVALID_STACK")
    root = Path(
        os.environ.get("ARCHGUARD_SECRETS_DIR", Path.home() / ".config" / "archguard" / stack)
    )
    if not root.is_absolute() or root.resolve().is_relative_to(ROOT):
        raise ValueError("INVALID_DIRECTORY")
    check_secrets(root)
    result = subprocess.run(
        ["docker", "compose", "--project-name", stack, "--file", "compose.yaml", *command],
        env=dict(os.environ, ARCHGUARD_SECRETS_DIR=str(root), COMPOSE_IGNORE_ORPHANS="true"),
        input=sql.encode("ascii"),
        capture_output=True,
        check=True,
        timeout=120,
        cwd=INFRA,
    )
    return result.stdout.decode().strip()


def _sql(stack: str, sql: str) -> str:
    return _compose(
        stack,
        [
            "exec",
            "-T",
            "postgres",
            "sh",
            "-ec",
            'export PGPASSWORD="$(cat /run/secrets/pg_admin)"; exec psql -XqAt -v ON_ERROR_STOP=1 -h 127.0.0.1 -U postgres -d archguard',
        ],
        "BEGIN; SET LOCAL search_path=archguard,pg_catalog; SET LOCAL lock_timeout='10s';\n"
        + sql
        + "\nCOMMIT;\n",
    )


def register(stack: str, p: Project, docs: dict[str, bytes], *, adopt: bool = False) -> None:
    p.validate()
    pid, ver = p.project_id, p.version
    # Keep data out of argv and out of psql commands. No package SQL or paths.
    payload = base64.b64encode(json.dumps(asdict(p)).encode()).decode()
    binaries = ",".join(
        f"('{pid}','{ver}','{k}',decode('{base64.b64encode(docs[k]).decode()}','base64'))"
        for k in p.sources
    )
    prefix = "ag_" + hashlib.sha256(pid.encode()).hexdigest()[:32]
    existing = _sql(
        stack, f"SELECT collection_name FROM scope WHERE project_id='{pid}' ORDER BY label;"
    )
    names = existing.splitlines() or [prefix + "_full", prefix + "_team"]
    if len(names) != 2 or not all(re.fullmatch(r"[a-z0-9_]{1,80}", n) for n in names):
        raise ValueError("INVALID_COLLECTIONS")
    _compose(
        stack, ["run", "--rm", "-T", "--no-deps", "--pull", "never", "vectors", "init", *names]
    )
    # A repeat of an older version must not silently roll back a newer draft.
    _sql(
        stack,
        f"""
    DO $op$
    DECLARE
        curator uuid;
        dev uuid;
        legacy boolean;
    BEGIN
        PERFORM pg_advisory_xact_lock(hashtextextended('project.{pid}',0));
        SELECT EXISTS(SELECT FROM project WHERE id='{pid}' AND draft_version IS NULL) INTO legacy;
        IF EXISTS(SELECT FROM package WHERE project_id='{pid}' AND version='{ver}') THEN
            RETURN;
        END IF;
        IF legacy <> {str(adopt).lower()} THEN
            RAISE EXCEPTION 'Use adopt only for a legacy installation';
        END IF;
        IF legacy AND (
            EXISTS(SELECT FROM review WHERE project_id='{pid}' AND
                    (base_sha<>'{p.base_sha}' OR status IN ('QUEUED','RUNNING')))
            OR EXISTS(SELECT FROM snapshot WHERE project_id='{pid}' AND status='BUILDING')
        ) THEN RAISE EXCEPTION 'Incompatible history or live work'; END IF;

        INSERT INTO project(id) VALUES ('{pid}') ON CONFLICT DO NOTHING;
        IF FOUND THEN
            INSERT INTO scope(project_id,label,collection_name) VALUES
                ('{pid}','TEAM','{names[1]}'),('{pid}','FULL','{names[0]}');
            INSERT INTO app_role(project_id,name,capabilities)
                VALUES ('{pid}','local_curator',ARRAY['review','import','publish']) RETURNING id INTO curator;
            INSERT INTO app_role(project_id,name,capabilities)
                VALUES ('{pid}','developer',ARRAY['review']) RETURNING id INTO dev;
            INSERT INTO role_scope SELECT '{pid}',curator,id FROM scope WHERE project_id='{pid}';
            INSERT INTO role_scope SELECT '{pid}',dev,id FROM scope WHERE project_id='{pid}' AND label='TEAM';
        END IF;
        INSERT INTO package(project_id,version,base_sha,rules_sha,body)
        VALUES ('{pid}','{ver}','{p.base_sha}','{p.rules_sha}',convert_from(decode('{payload}','base64'),'UTF8')::jsonb);
        INSERT INTO package_file(project_id,version,source_key,content) VALUES {binaries};
        IF legacy THEN
            IF EXISTS (
                SELECT FROM project pr JOIN snapshot s ON pr.active_snapshot_id=s.id
                JOIN ingest_batch b ON b.project_id=pr.id AND b.id=s.batch_id
                JOIN package k ON k.project_id=pr.id AND k.version='{ver}'
                WHERE pr.id='{pid}' AND (
                    b.manifest->'policy' IS DISTINCT FROM
                    (SELECT r->'parameters' FROM jsonb_array_elements(k.body->'config'->'rules') r WHERE r->>'id'='CDC-01')
                    OR EXISTS(SELECT FROM jsonb_each(b.manifest->'documents') d
                        WHERE k.body->'hashes'->>d.key IS DISTINCT FROM d.value->>'sha256')
                )
            ) THEN RAISE EXCEPTION 'Incompatible legacy data'; END IF;
            UPDATE snapshot SET package_version='{ver}' WHERE project_id='{pid}' AND package_version IS NULL;
        END IF;
        UPDATE project SET draft_version='{ver}' WHERE id='{pid}';
    END $op$;
    """,
    )


def grant(stack: str, pid: str, subject: str, role: str) -> None:
    if not re.fullmatch(ID, pid) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,47}", subject):
        raise ValueError("INVALID_SUBJECT")
    name = {"curator": "local_curator", "developer": "developer"}[role]
    _sql(
        stack,
        f"""
    DO $grant$
    DECLARE actor uuid; target uuid;
    BEGIN
        PERFORM pg_advisory_xact_lock(hashtextextended('archguard.access',0));
        SELECT id INTO STRICT target FROM app_role WHERE project_id='{pid}' AND name='{name}';
        INSERT INTO local_identity(alias,subject_id) VALUES ('{subject}',gen_random_uuid()) ON CONFLICT DO NOTHING;
        SELECT subject_id INTO STRICT actor FROM local_identity WHERE alias='{subject}';
        INSERT INTO operator_grant VALUES ('{pid}',actor,target)
          ON CONFLICT(project_id,subject_id) DO UPDATE SET role_id=excluded.role_id;
        DELETE FROM membership WHERE project_id='{pid}' AND subject_id=actor AND role_id<>target;
        INSERT INTO membership VALUES ('{pid}',actor,target) ON CONFLICT DO NOTHING;
        INSERT INTO audit_event(project_id,actor_ref,action) VALUES ('{pid}',actor,'operator.grant.{role}');
    END $grant$;
    """,
    )


def request(project: Project, path: str, after: str, task: str) -> dict[str, str]:
    if path not in project.base_files:
        raise ValueError("UNKNOWN_PATH")

    def lines(body: str) -> list[str]:
        return [s + "\n" for s in body.split("\n")]

    diff = "".join(
        difflib.unified_diff(
            lines(project.base_files[path]), lines(after), fromfile="a/" + path, tofile="b/" + path
        )
    )
    fields = {
        "project_id": project.project_id,
        "task": task,
        "diff": diff,
        "base_sha": project.base_sha,
        "head_sha": manifest_sha({**project.base_files, path: after}),
    }
    verify_request(project, fields)
    return fields


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="action", required=True)
    patch = commands.add_parser("request", allow_abbrev=False)
    patch.add_argument("directory", type=Path)
    patch.add_argument("--path", required=True)
    patch.add_argument("--after", type=Path, required=True)
    patch.add_argument("--task", default="Проверить изменение")
    for action in ("register", "adopt", "grant", "validate"):
        sub = commands.add_parser(action, allow_abbrev=False)
        if action != "validate":
            sub.add_argument("--stack", required=True)
        if action == "grant":
            sub.add_argument("--project-id", required=True)
            sub.add_argument("--subject", required=True)
            sub.add_argument("--role", choices=("curator", "developer"), required=True)
        else:
            sub.add_argument("directory", type=Path)
    args = parser.parse_args()
    try:
        if args.action == "grant":
            grant(args.stack, args.project_id, args.subject, args.role)
            print("OK")
            return
        project, docs = load(args.directory)
        if args.action == "request":
            if not args.after.is_file() or args.after.stat().st_size > 4194304:
                raise ValueError("INVALID_FILE")
            print(
                json.dumps(
                    request(project, args.path, args.after.read_bytes().decode(), args.task),
                    ensure_ascii=False,
                )
            )
            return
        if args.action != "validate":
            register(args.stack, project, docs, adopt=args.action == "adopt")
        print(
            f"{project.project_id} version={project.version} base_sha={project.base_sha} rules_sha={project.rules_sha}"
        )
    except (OSError, ValueError, RecursionError, StackError, subprocess.SubprocessError) as error:
        parser.error(str(error) if type(error) is ValueError else "PROJECT_OPERATION_FAILED")


if __name__ == "__main__":
    main()
