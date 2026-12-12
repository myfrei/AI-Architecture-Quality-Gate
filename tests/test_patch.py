import difflib
import unittest
from types import MappingProxyType

from archguard.policy.models import FileChange, InvalidInput
from archguard.policy.patch import apply_patch, is_safe_path

PATH = "cdc/status.json"
HEADER = f"--- a/{PATH}\n+++ b/{PATH}\n"
REPLACE = "@@ -1 +1 @@\n-old\n+new\n"


def make_diff(path: str, before: str, after: str, context: int = 3) -> str:
    return "".join(
        difflib.unified_diff(
            [s + "\n" for s in before.split("\n")],
            [s + "\n" for s in after.split("\n")],
            f"a/{path}",
            f"b/{path}",
            n=context,
        )
    )


class PatchTests(unittest.TestCase):
    def assert_rejected(
        self, diff: str, code: str = "INVALID_DIFF", base: dict[str, str] | None = None
    ) -> None:
        files = {PATH: "old"} if base is None else base
        with self.assertRaises(InvalidInput) as caught:
            apply_patch(files, diff)
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(str(caught.exception), code)

    def test_multiple_files_hunks_and_line_numbers(self) -> None:
        before = "a\nb\nc\nd\ne\nf\ng\nh\ni"
        after = "a\nnew\nещё\nb\nc\nd\ne\ng\nh\ni"
        second = "services/quiz/update.sql"
        files = MappingProxyType({PATH: before, second: "old"})
        patch = make_diff(PATH, before, after, context=1) + make_diff(second, "old", "new")
        self.assertEqual(
            apply_patch(files, patch),
            (
                FileChange(PATH, before, after, (2, 3), (6,)),
                FileChange(second, "old", "new", (1,), (1,)),
            ),
        )

    def test_git_headers_and_optional_function_context(self) -> None:
        git = f"diff --git a/{PATH} b/{PATH}\n"
        for index in ("", "index 56a8192..81ecba3\n", "index 56a8192..81ecba3 100644\n"):
            with self.subTest(index=index):
                diff = git + index + HEADER + "@@ -1,1 +1,1 @@ name\n-old\n+new\n"
                self.assertEqual(apply_patch({PATH: "old"}, diff)[0].after, "new")

    def test_zero_length_ranges_and_empty_rows(self) -> None:
        for before, after in (
            ("a", "x\na"),
            ("a", "a\nx"),
            ("a\nb", "b"),
            ("a\nb", "a"),
            ("", "текст"),
            ("a", ""),
            ("\n\nb\n", "\nb\n\n"),
            ("a\nb\nc", "a\n\nc"),
        ):
            with self.subTest(before=before, after=after):
                diff = make_diff(PATH, before, after, context=0)
                (change,) = apply_patch({PATH: before}, diff)
                self.assertEqual(change.after, after)

    def test_header_like_content_and_unicode_are_literal(self) -> None:
        before = "-- a/example\n@@"
        after = "++ b/example\n\u2028\tёж"
        diff = make_diff(PATH, before, after)
        (change,) = apply_patch({PATH: before}, diff)
        self.assertEqual(change, FileChange(PATH, before, after, (1, 2), (1, 2)))

    def test_unsafe_paths_are_invalid_even_when_present_in_manifest(self) -> None:
        self.assertTrue(is_safe_path(".github/sub-dir/test_2.txt"))
        self.assertTrue(is_safe_path("a/" + "b" * 254))
        for path in (
            "",
            "/abs",
            "a//b",
            "./a",
            "a/../b",
            "a/",
            ".GiT/config",
            "a/.git/x",
            "C:/file",
            r"a\b",
            "a%2fb",
            "a b",
            "a\tb",
            "a/" + "b" * 255,
        ):
            with self.subTest(path=path):
                self.assertFalse(is_safe_path(path))
                self.assert_rejected(make_diff(path, "old", "new"), base={path: "old"})

    def test_unknown_path_and_duplicate_file_are_atomic(self) -> None:
        base = {PATH: "old"}
        first = HEADER + REPLACE
        self.assert_rejected(first + first, base=base)
        self.assert_rejected(first + make_diff("other", "x", "y"), "UNKNOWN_PATH", base)
        self.assertEqual(base, {PATH: "old"})

    def test_rejects_untrusted_file_headers_and_metadata(self) -> None:
        git = f"diff --git a/{PATH} b/{PATH}\n"
        for header in (
            f"--- /dev/null\n+++ b/{PATH}\n",
            f"--- a/{PATH}\n+++ /dev/null\n",
            f"--- a/{PATH}\n+++ b/other\n",
            "diff --git a/wrong b/wrong\n" + HEADER,
            git + "index deadbee..acdcbee 120000\n" + HEADER,
            git + "index deadbee..acdcbee 160000\n" + HEADER,
            git + "index 0000000..acdcbee\n" + HEADER,
            git + "old mode 100644\nnew mode 100755\n" + HEADER,
            git + "rename from file\nrename to other\n" + HEADER,
            git + "GIT binary patch\n",
        ):
            with self.subTest(header=header):
                self.assert_rejected(header + REPLACE)

    def test_invalid_framing_and_encoding(self) -> None:
        patch = HEADER + REPLACE
        for diff in (
            "",
            HEADER,
            REPLACE,
            patch[:-1],
            patch.replace("\n", "\r\n"),
            patch.replace("new", "\x00"),
            patch.replace("new", "\ud800"),
            patch + "\n",
            patch + "\\ No newline at end of file\n",
        ):
            with self.subTest(diff=diff):
                self.assert_rejected(diff)

    def test_rejects_wrong_ranges_missing_context_and_noops(self) -> None:
        for hunk in (
            "@@ -0 +1 @@\n-old\n+new\n",
            "@@ -1 +0 @@\n-old\n+new\n",
            "@@ -2 +2 @@\n-old\n+new\n",
            "@@ -1 +2 @@\n-old\n+new\n",
            "@@ -1 +1,2 @@\n-old\n+new\n",
            "@@ -1,2 +1 @@\n-old\n+new\n",
            "@@ -1 +1 @@\n-wrong\n+new\n",
            "@@ -1 +1,2 @@\n wrong\n+new\n",
            "@@ -1 +1 @@\n-old\n",
            "@@ -1 +1 @@\n old\n",
            "@@ -1 +1 @@\n-old\n+old\n",
            "@@ -1 +0,0 @@\n-old\n",
            "@@ -1 +1 @@\n?old\n+new\n",
            f"@@ -{'1' * 5000} +1 @@\n-old\n+new\n",
            REPLACE + REPLACE,
            REPLACE + "+extra\n",
        ):
            with self.subTest(hunk=hunk[:50]):
                self.assert_rejected(HEADER + hunk)

    def test_exact_utf8_byte_limit(self) -> None:
        prefix = HEADER + "@@ -1 +1 @@\n-old\n+ё"
        patch = prefix + "x" * (65_535 - len(prefix.encode())) + "\n"
        self.assertEqual(len(patch.encode()), 65_536)
        self.assertTrue(apply_patch({PATH: "old"}, patch))
        self.assert_rejected(patch[:-1] + "x\n", "DIFF_LIMIT")

    def test_file_limit(self) -> None:
        files = {f"p{i}": "old" for i in range(21)}
        diffs = [make_diff(path, value, "new") for path, value in files.items()]
        self.assertEqual(len(apply_patch(files, "".join(diffs[:20]))), 20)
        self.assert_rejected("".join(diffs), "DIFF_LIMIT", files)

    def test_line_budget_counts_additions_and_deletions_across_files(self) -> None:
        old = "\n".join(["a"] * 249)
        new = "\n".join(["b"] * 249)
        files = {PATH: old, "other": "old"}
        first = make_diff(PATH, old, new)
        self.assertEqual(len(apply_patch(files, first + make_diff("other", "old", "new"))), 2)
        self.assert_rejected(first + make_diff("other", "old", "new\nx"), "DIFF_LIMIT", files)
