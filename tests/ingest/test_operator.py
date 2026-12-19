import hashlib
import json
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from infra import ingest


class OperatorTests(unittest.TestCase):
    def test_worker_has_only_code_and_input(self) -> None:
        raw = b"private fixture"
        response = json.dumps({"sha256": hashlib.sha256(raw).hexdigest()}).encode()
        with patch.object(
            subprocess,
            "run",
            return_value=subprocess.CompletedProcess([], 0, stdout=response),
        ) as run:
            ingest.decode("adr-cdc", raw)
        args = run.call_args.args[0]
        self.assertIn("--read-only", args)
        for option, expected in (
            ("--network", "none"),
            ("--user", "65532:65532"),
            ("--cap-drop", "ALL"),
            ("--pull", "never"),
        ):
            self.assertEqual(args[args.index(option) + 1], expected)
        self.assertEqual(args.count("--volume"), 1)
        self.assertTrue(args[args.index("--volume") + 1].endswith(":/app/backend:ro"))
        self.assertNotIn("--env", args)
        self.assertNotIn("--privileged", args)
        self.assertEqual(run.call_args.kwargs["input"], raw)
        self.assertLessEqual(run.call_args.kwargs["timeout"], 120)

    def test_worker_source_hash_is_checked_before_registration(self) -> None:
        result = subprocess.CompletedProcess([], 0, stdout=b'{"sha256":"unexpected"}')
        with (
            patch.object(subprocess, "run", return_value=result),
            self.assertRaises(ValueError),
        ):
            ingest.decode("adr-cdc", b"fixture")

    def test_reject_invalid_ambiguous_revision(self) -> None:
        for versions in (["bad-key=1"], ["owners=1", "owners=2"], ["owners=0"]):
            with self.subTest(versions=versions), self.assertRaises(ValueError):
                ingest.ingest(
                    "test", Path(__file__).resolve().parents[2] / "examples/orders", versions
                )

    def test_external_network_is_refused_before_sending_data(self) -> None:
        with (
            patch.object(ingest, "check_secrets"),
            patch.object(Path, "is_dir", return_value=True),
            patch.object(subprocess, "check_output", return_value=b"false\n"),
            patch.object(subprocess, "run") as run,
            self.assertRaisesRegex(ValueError, "network"),
        ):
            ingest.job("test", "register", data=b"fixture")
        run.assert_not_called()
