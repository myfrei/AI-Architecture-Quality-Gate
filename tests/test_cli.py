import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "examples/quiz/quiz.json"


def request(case: str) -> bytes:
    return subprocess.check_output(
        [sys.executable, "-B", str(ROOT / "examples/quiz/request.py"), case], timeout=10
    )


def run_cli(raw: bytes, manifest: Path | None = MANIFEST) -> subprocess.CompletedProcess[bytes]:
    args = [] if manifest is None else ["--manifest", str(manifest)]
    return subprocess.run(
        [sys.executable, "-B", "-m", "archguard", *args],
        input=raw,
        capture_output=True,
        cwd=ROOT,
        env={**os.environ, "PYTHONPATH": str(ROOT / "backend")},
        timeout=10,
        check=False,
    )


class CliTests(unittest.TestCase):
    def test_missing_arguments_are_not_a_review_verdict(self) -> None:
        result = run_cli(b"{}", None)
        self.assertEqual(result.returncode, 4)
        self.assertEqual(result.stdout, b"")
        self.assertEqual(json.loads(result.stderr), {"error": "INVALID_ARGUMENTS"})

    def test_machine_readable_verdict_and_exit_codes(self) -> None:
        for case, verdict, code in (("P01", "BLOCK", 1), ("P03", "PASS", 0), ("U01", "REVIEW", 2)):
            with self.subTest(case=case):
                raw = request(case)
                self.assertEqual(
                    set(json.loads(raw)), {"project_id", "base_sha", "head_sha", "task", "diff"}
                )
                result = run_cli(raw)
                self.assertEqual(result.stderr, b"")
                self.assertEqual(result.returncode, code)
                payload = json.loads(result.stdout)
                self.assertEqual(payload["verdict"], verdict)
                self.assertEqual(payload["head_sha"], json.loads(raw)["head_sha"])
                self.assertNotIn("diff", payload)
                self.assertNotIn("task", payload)
                self.assertNotIn("capture_cycle", payload)

    def test_invalid_input_never_echoes_content_or_returns_verdict(self) -> None:
        raw = request("P03")
        for payload, error in (
            (b'{"task":"private-marker",' + raw[1:], "INVALID_REQUEST"),
            (b'{"task":"private-marker", "x":NaN}', "INVALID_REQUEST"),
            (b"\xff", "INVALID_REQUEST"),
            (b"[" * 5000 + b"]" * 5000, "INVALID_REQUEST"),
            (raw + b" " * (512 * 1024), "INVALID_REQUEST"),
            (raw.replace(b'"quiz"', b'"private-marker"'), "PROJECT_MISMATCH"),
        ):
            with self.subTest(error=error):
                result = run_cli(payload)
                self.assertEqual(result.returncode, 3)
                self.assertEqual(result.stdout, b"")
                self.assertEqual(json.loads(result.stderr), {"error": error})

    def test_invalid_or_missing_manifest_is_a_configuration_error(self) -> None:
        with TemporaryDirectory() as folder:
            path = Path(folder) / "manifest.json"
            for body in (None, b"{}", b'{"project_id":"other",' + MANIFEST.read_bytes()[1:]):
                if body is not None:
                    path.write_bytes(body)
                result = run_cli(request("P03"), path)
                self.assertEqual(result.returncode, 4)
                self.assertEqual(result.stdout, b"")
                self.assertEqual(json.loads(result.stderr), {"error": "INVALID_MANIFEST"})
