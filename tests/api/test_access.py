"""Operator credentials, authorization boundary and bounded decoder transport."""

import hashlib
import os
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch
from uuid import uuid4

from infra import access, stack

from archguard import ipc
from archguard.api import decoder
from archguard.ingest.batch import PNG


class OperatorTests(unittest.TestCase):
    def test_only_digest_reaches_database_and_rotation_replaces_header(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "secrets"
            stack.initialize(root)
            with (
                patch.dict(os.environ, ARCHGUARD_SECRETS_DIR=str(root)),
                patch("infra.access.subprocess.run") as run,
            ):
                target = access.execute("example", "issue", "A")
                stack.private_path(target, 0o600)
                value = target.read_bytes().strip().split()[-1]
                self.assertEqual(len(value), 64)
                self.assertNotIn(value, run.call_args.kwargs["input"])
                self.assertIn(
                    hashlib.sha256(value).hexdigest().encode(), run.call_args.kwargs["input"]
                )
                access.execute("example", "issue", "A")
                self.assertNotIn(value, target.read_bytes())
                previous = target.read_bytes()
                run.side_effect = OSError
                with self.assertRaises(OSError):
                    access.execute("example", "issue", "A")
                self.assertEqual(target.read_bytes(), previous)
                self.assertEqual(set(p.name for p in root.iterdir()), {*stack.KEYS, target.name})

    def test_rejects_untrusted_aliases_and_expiration(self) -> None:
        for project, alias, hours in (("quiz", "a!", 1), ("../quiz", "A", 1), ("quiz", "A", 25)):
            with self.assertRaises(ValueError):
                access.execute(project, "issue", alias, hours)


class TransportTests(unittest.TestCase):
    def test_decoder_pool_accepts_only_measured_sizes(self) -> None:
        for size in ("0", "1", "2", "3", "4", "", "1.5"):
            with patch.dict(os.environ, ARCHGUARD_DECODER_SLOTS=size):
                if size in ("1", "2"):
                    self.assertEqual(decoder.slots(), int(size))
                else:
                    with self.assertRaises(ValueError):
                        decoder.slots()

    def test_partial_frames(self) -> None:
        conn = Mock()
        conn.recv.side_effect = [b"\0", b"\0\0", b"\3", b"ab", b"c"]
        self.assertEqual(ipc.receive(conn, 3), b"abc")

    def test_large_and_truncated_frames(self) -> None:
        for chunks in ([b""], [struct.pack("!I", 4)], [struct.pack("!I", 3), b"x", b""]):
            conn = Mock()
            conn.recv.side_effect = chunks
            with self.assertRaises(ValueError):
                ipc.receive(conn, 3)


try:
    from archguard.api import http
    from archguard.api.access import Fault, Principal, authenticate, current, token_digest
except ModuleNotFoundError as exc:
    if exc.name not in {"fastapi", "psycopg"}:
        raise
    http_available = False
else:
    http_available = True


@unittest.skipUnless(http_available, "Requires the API image")
class BoundaryTests(unittest.TestCase):
    def test_denial_audit_only_receives_actor_and_correlation_id(self) -> None:
        actor = Principal("quiz", uuid4(), uuid4(), "FULL", 3, frozenset({"review"}))
        trace = uuid4().hex
        with patch.object(http, "connect") as connect:
            http._record_denial(actor, trace)
            execute = connect.return_value.__enter__.return_value.execute
            self.assertEqual(execute.call_args.args[1], (actor.project_id, actor.subject_id, trace))
            connect.side_effect = OSError
            http._record_denial(actor, trace)

    def test_single_well_formed_bearer_only(self) -> None:
        key = "a" * 64
        valid = f"Bearer {key}"
        self.assertEqual(token_digest([valid]), hashlib.sha256(key.encode()).hexdigest())
        for headers in ([], [valid, valid], [valid + " "], [valid[:-1]], ["Basic " + key]):
            with self.assertRaises(Fault) as ctx:
                token_digest(headers)
            self.assertEqual(ctx.exception.status, 401)

    def test_unknown_credential_and_missing_membership_are_distinct(self) -> None:
        db = Mock()
        db.execute.return_value.fetchone.return_value = None
        with self.assertRaises(Fault) as ctx:
            authenticate(db, "a" * 64, "a")
        self.assertEqual(ctx.exception.status, 401)
        db.execute.return_value.fetchall.return_value = []
        with self.assertRaises(Fault) as ctx:
            current(db, uuid4(), "other")
        self.assertEqual(ctx.exception.status, 404)

    def test_no_capabilities_inherited_from_another_scope(self) -> None:
        db = Mock()
        full = uuid4()
        db.execute.return_value.fetchall.return_value = [
            (full, "FULL", 7, ["review"]),
            (uuid4(), "TEAM", 7, ["review", "publish"]),
        ]
        actor = current(db, uuid4(), "other")
        self.assertEqual(actor.scope_id, full)
        with self.assertRaises(Fault):
            actor.require("publish")

    def test_rights_changed_between_parse_and_commit(self) -> None:
        request, action = MagicMock(), Mock()
        subject, scope = uuid4(), uuid4()
        request.state.actor = Principal("quiz", subject, scope, "FULL", 3, frozenset({"review"}))
        newer = Principal("quiz", subject, scope, "FULL", 5, frozenset({"review"}))
        with (
            patch.object(http, "connect"),
            patch.object(http, "authenticate", return_value=newer),
            self.assertRaises(Fault) as ctx,
        ):
            http._authorized(request, action)
        self.assertEqual(ctx.exception.status, 404)
        action.assert_not_called()

    def test_crop_rejects_traversal_corruption_non_png_and_links(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            png = PNG + b"fixture"
            digest = hashlib.sha256(png).hexdigest()
            target = root / digest
            target.write_bytes(png)
            with patch.object(http, "OBJECTS", root):
                self.assertEqual(http.crop(digest), png)
                for key in ("../" + digest, "a" * 64):
                    with self.assertRaises(Fault):
                        http.crop(key)
                target.write_bytes(png + b"changed")
                with self.assertRaises(Fault):
                    http.crop(digest)
                other = hashlib.sha256(b"plain").hexdigest()
                (root / other).write_bytes(b"plain")
                with self.assertRaises(Fault):
                    http.crop(other)
                target.rename(root / "file")
                target.symlink_to(root / "file")
                with self.assertRaises(Fault):
                    http.crop(digest)
