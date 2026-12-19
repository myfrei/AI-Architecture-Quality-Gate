import json
import unittest
from pathlib import Path

from archguard.policy import InvalidInput, TrustedManifest, evaluate, manifest_sha

EXAMPLES = Path(__file__).resolve().parents[1] / "examples/quiz"


class ManifestTests(unittest.TestCase):
    def setUp(self) -> None:
        self.data = json.loads((EXAMPLES / "quiz.json").read_text(encoding="utf-8"))

    def test_pinned_digest_and_independent_snapshot(self) -> None:
        manifest = TrustedManifest.from_dict(self.data)
        self.assertEqual(
            manifest.base_sha, "1515a1be90a130e5d0f8e4cf8a2c620e520a4295be357ace8aed02bbf9e6dfa3"
        )
        self.assertEqual(
            manifest_sha(dict(reversed(self.data["base_files"].items()))), manifest.base_sha
        )
        self.data["base_files"].clear()
        self.data["policy"]["allowed_tables"].append("notification.delivery")
        self.assertEqual(manifest_sha(manifest.base_files), manifest.base_sha)
        self.assertNotIn("notification.delivery", manifest.policy.allowed_tables)

    def test_rejects_incomplete_or_unusable_authority(self) -> None:
        policy = self.data["policy"]
        invalid: object
        for invalid in (
            {},
            [],
            self.data | {"project_id": " "},
            self.data | {"project_id": 1},
            self.data | {"catalog": {}},
            self.data | {"base_files": []},
            self.data | {"base_files": {}},
            self.data | {"base_files": {"other/x": "text"}},
            self.data | {"policy": None},
            self.data | {"policy": policy | {"connector": "other"}},
            self.data | {"policy": policy | {"source": ""}},
            self.data | {"policy": policy | {"source": "adr-cdc@0#p1.2"}},
            self.data | {"policy": policy | {"source": "https://example.org"}},
            self.data | {"policy": policy | {"allowed_tables": []}},
            self.data | {"policy": policy | {"allowed_tables": ["a.b", "a.b"]}},
            self.data | {"policy": policy | {"allowed_tables": ["a.*"]}},
            self.data | {"policy": policy | {"allowed_tables": "a.b"}},
            self.data | {"policy": policy | {"allowed_tables": [[]]}},
        ):
            with (
                self.subTest(data=invalid),
                self.assertRaisesRegex(InvalidInput, "INVALID_MANIFEST"),
            ):
                TrustedManifest.from_dict(invalid)

    def test_rejects_untrusted_paths_and_invalid_text_in_any_base_file(self) -> None:
        for path, body in (
            ("../x", ""),
            (".GIT/config", "x"),
            ("x", "line\r\n"),
            ("x", "\ud800"),
            ("x", "\x00"),
            ("x", None),
            ("x", "x" * (4 * 1024 * 1024)),
        ):
            files = self.data["base_files"] | {path: body}
            with self.subTest(path=path), self.assertRaisesRegex(InvalidInput, "INVALID_MANIFEST"):
                TrustedManifest.from_dict(self.data | {"base_files": files})

    def test_bad_request_is_rejected_before_patch_processing(self) -> None:
        manifest = TrustedManifest.from_dict(self.data)
        valid = dict(
            project_id="quiz",
            base_sha=manifest.base_sha,
            head_sha="d" * 64,
            task="Проверка",
            diff="?",
        )
        invalid: object
        for invalid in (
            [],
            {},
            valid | {"task": ""},
            valid | {"task": " "},
            valid | {"task": "x" * 2001},
            valid | {"task": "\ud800"},
            valid | {"task": "\x00"},
            valid | {"base_sha": "0" * 40},
            valid | {"head_sha": "A" * 64},
            valid | {"diff": None},
        ):
            with (
                self.subTest(data=invalid),
                self.assertRaisesRegex(InvalidInput, "INVALID_REQUEST"),
            ):
                evaluate(manifest, invalid)
