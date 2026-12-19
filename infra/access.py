"""Operator-only lifecycle of local credentials. Never print bearer tokens."""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from infra.stack import INFRA, StackError, check_secrets, private_path  # noqa: E402


def execute(
    project: str, action: str, alias: str, hours: int = 8, project_id: str | None = None
) -> Path:
    if (
        not re.fullmatch("[a-z0-9][a-z0-9_-]{0,47}", project)
        or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,47}", alias)
        or (action in {"suspend", "restore"} and not project_id)
        or (project_id is not None and not re.fullmatch(r"[a-z][a-z0-9_-]{0,62}", project_id))
        or not 1 <= hours <= 24
        or action not in {"issue", "revoke", "suspend", "restore"}
    ):
        raise ValueError("Invalid operator request")
    root = Path(
        os.environ.get("ARCHGUARD_SECRETS_DIR", Path.home() / ".config" / "archguard" / project)
    )
    if not root.is_absolute() or root.resolve().is_relative_to(INFRA.parent):
        raise ValueError("Unsafe credential path")
    check_secrets(root)
    target = root / f"api_{alias}.header"
    if target.exists() or target.is_symlink():
        private_path(target, 0o600)
    # The SQL interpreter only receives an allowlisted alias, bounded integer and SHA-256.
    token = secrets.token_hex(32)
    digest = hashlib.sha256(token.encode("ascii")).hexdigest()
    commands = {
        "issue": f"UPDATE local_identity SET token_hash='{digest}',valid_until=now()+interval '{int(hours)} hours' WHERE alias='{alias}';",
        "revoke": f"UPDATE local_identity SET token_hash=NULL,valid_until=NULL WHERE alias='{alias}';",
        "suspend": f"""DELETE FROM membership m USING local_identity i
            WHERE m.project_id='{project_id}' AND i.alias='{alias}'
              AND m.subject_id=i.subject_id;""",
        "restore": f"INSERT INTO membership(project_id,subject_id,role_id) SELECT g.project_id,g.subject_id,g.role_id FROM operator_grant g JOIN local_identity i USING(subject_id) WHERE alias='{alias}' AND g.project_id='{project_id}' ON CONFLICT DO NOTHING;",
    }
    sql = f"""
        BEGIN;
        SET LOCAL search_path=archguard,pg_catalog;
        SET LOCAL lock_timeout='5s';
        DO $$ BEGIN
            IF NOT EXISTS (SELECT FROM local_identity WHERE alias='{alias}') THEN
                RAISE EXCEPTION 'No such principal';
            END IF;
        END $$;
        {commands[action]}
        INSERT INTO audit_event(project_id,actor_ref,action)
            SELECT g.project_id,g.subject_id,'operator.{action}' FROM operator_grant g JOIN local_identity i USING(subject_id) WHERE i.alias='{alias}' AND ('{action}' IN ('issue','revoke') OR g.project_id='{project_id}');
        COMMIT;
    """
    with tempfile.NamedTemporaryFile(dir=root, delete=False) as stage:
        if action == "issue":
            stage.write(f"Authorization: Bearer {token}\n".encode("ascii"))
            stage.flush()
            os.fsync(stage.fileno())
    try:
        subprocess.run(
            [
                "docker",
                "compose",
                "--project-name",
                project,
                "--file",
                "compose.yaml",
                "exec",
                "-T",
                "postgres",
                "/bin/sh",
                "-ec",
                'export PGPASSWORD="$(cat /run/secrets/pg_admin)"; exec psql -Xq -v ON_ERROR_STOP=1 -h 127.0.0.1 -U postgres -d archguard',
            ],
            input=sql.encode("ascii"),
            check=True,
            timeout=20,
            cwd=INFRA,
            capture_output=True,
            env=dict(os.environ, ARCHGUARD_SECRETS_DIR=str(root)),
        )
        if action == "issue":
            os.replace(stage.name, target)
    finally:
        Path(stage.name).unlink(missing_ok=True)
    return target


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("action", choices=("issue", "revoke", "suspend", "restore"))
    parser.add_argument("alias")
    parser.add_argument("--project-id")
    parser.add_argument("--project", default="archguard")
    parser.add_argument("--hours", type=int, default=8)
    args = parser.parse_args()
    try:
        target = execute(args.project, args.action, args.alias, args.hours, args.project_id)
    except (OSError, ValueError, StackError, subprocess.SubprocessError):
        print("ACCESS_UPDATE_FAILED", file=sys.stderr)
        return 1
    print(target if args.action == "issue" else "OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
