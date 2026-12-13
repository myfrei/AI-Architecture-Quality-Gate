import assert from "node:assert/strict";
import { test } from "node:test";

import { findDiffRow, parseDiff } from "../src/diff.ts";

const header = (path = "cdc/status.json") =>
  "--- a/" + path + "\n+++ b/" + path + "\n";
const replace = "@@ -1 +1 @@\n-old\n+new\n";

test("P01 highlights the added table without unchanged context or JSON delimiters", () => {
  const input =
    header() +
    "@@ -1 +1 @@\n" +
    '-{"include":["notification.outbox"],"topic":"notification.status"}\n' +
    '+{"include":["notification.outbox","notification.delivery"],"topic":"notification.status"}\n';
  const file = parseDiff(input)[0]!;
  assert.equal(file.path, "cdc/status.json");
  assert.equal(file.additions, 1);
  assert.equal(file.deletions, 1);
  assert.equal(findDiffRow(file, 1), 2);
  assert.equal(file.rows[1]!.highlight, undefined);
  const added = file.rows[2]!;
  assert.ok(added.highlight);
  assert.equal(added.text.slice(...added.highlight), "notification.delivery");
});

test("multi-file and multi-hunk patches preserve actual old and new line offsets", () => {
  const files = parseDiff(
    header() +
      "@@ -1,2 +1,4 @@\n a\n+новая\n+\n b\n@@ -5,3 +7,2 @@\n e\n-f\n g\n" +
      "diff --git a/query.sql b/query.sql\nindex 2abc..7890 100644\n" +
      header("query.sql") +
      "@@ -9,1 +9 @@ UPDATE\n-old\n+new\n",
  );
  assert.equal(files.length, 2);
  const first = files[0]!;
  assert.deepEqual(
    first.rows.map(({ kind, oldLine, newLine }) => [kind, oldLine, newLine]),
    [
      ["hunk", null, null],
      ["context", 1, 1],
      ["add", null, 2],
      ["add", null, 3],
      ["context", 2, 4],
      ["hunk", null, null],
      ["context", 5, 7],
      ["remove", 6, null],
      ["context", 7, 8],
    ],
  );
  assert.equal(first.rows[3]!.text, "");
  assert.equal(findDiffRow(first, 5), -1);
  assert.equal(findDiffRow(first, 8), 8);
  assert.equal(files[1]!.path, "query.sql");
  assert.equal(findDiffRow(files[1]!, 9), 2);
});

test("zero-length ranges and deletion-only findings use the surviving line or removal", () => {
  const inserted = parseDiff(header() + "@@ -0,0 +1 @@\n+first\n")[0]!;
  assert.equal(inserted.rows[1]!.newLine, 1);
  const removed = parseDiff(header() + "@@ -3 +2,0 @@\n-last\n")[0]!;
  assert.equal(removed.rows[1]!.newLine, null);
  assert.equal(findDiffRow(removed, 2), 1);
  assert.equal(findDiffRow(removed, 3), 1);
  assert.equal(findDiffRow(removed, 0), -1);
  assert.equal(findDiffRow(removed, 10), -1);
  const middle = parseDiff(header() + "@@ -2,2 +2 @@\n-line\n next\n")[0]!;
  assert.equal(findDiffRow(middle, 2), 2);
});

test("literal markup and header-like text stay inert, highlight offsets preserve Unicode pairs", () => {
  const file = parseDiff(
    header() +
      "@@ -1,3 +1,3 @@\n--- a/test\n+++ b/test\n контекст\n-ёж😀!\n+ёж😃!\n" +
      "@@ -5 +5 @@\n-text\n+<script>document.title = 'hello'</script>\n",
  )[0]!;
  assert.equal(file.rows[1]!.text, "-- a/test");
  assert.equal(file.rows[2]!.text, "++ b/test");
  for (const [index, emoji] of [
    [4, "😀"],
    [5, "😃"],
  ] as const) {
    const row = file.rows[index]!;
    assert.ok(row.highlight);
    assert.equal(row.text.slice(...row.highlight), emoji);
  }
  assert.equal(file.rows[8]!.text, "<script>document.title = 'hello'</script>");
});

test("malformed framing, coordinates, paths and metadata fail without echoing input", () => {
  for (const input of [
    "",
    header(),
    header() + replace.trimEnd(),
    header() + replace.replaceAll("\n", "\r\n"),
    header() + replace.replace("new", "\u0000"),
    header() + replace.replace("new", "\ud800"),
    header() + replace + header() + replace,
    header() + replace + replace,
    header() + "@@ -0 +1 @@\n-old\n+new\n",
    header() + "@@ -1 +1,2 @@\n-old\n+new\n",
    header() + "@@ -1 +1 @@\n-old\n+old\n",
    header() + "@@ -1 +2 @@\n-old\n+new\n",
    header() + "@@ -1 +1 @@\n?bad\n",
    header() + "@@ -1,0 +1,0 @@\n",
    "--- a/a\n+++ b/b\n" + replace,
    "diff --git a/a b/b\n" + header() + replace,
    "diff --git a/a b/a\nindex 0000..ffff\n" + header("a") + replace,
    ...[
      ".git/info",
      "../secret",
      "a//b",
      "x%2fy",
      "a\\b",
      "<script>",
      "x".repeat(257),
    ].map((path) => header(path) + replace),
  ]) {
    assert.throws(() => parseDiff(input), {
      name: "Error",
      message: "Проверьте формат unified diff, пути и номера строк.",
    });
  }
});

test("byte, file and changed-line limits match the server's UTF-8 envelope", () => {
  const prefix = header() + "@@ -1 +1 @@\n-old\n+";
  const exact =
    prefix + "я".repeat(100) + "a".repeat(65_536 - prefix.length - 201) + "\n";
  assert.equal(parseDiff(exact).length, 1);
  assert.throws(() => parseDiff(exact.replace("я", "яя")));
  const batch = Array.from(
    { length: 20 },
    (_, i) => header("file_" + i) + replace,
  ).join("");
  assert.equal(parseDiff(batch).length, 20);
  assert.throws(() => parseDiff(batch + header() + replace));
  const bulk = header() + "@@ -0,0 +1,500 @@\n" + "+x\n".repeat(500);
  assert.equal(parseDiff(bulk)[0]!.additions, 500);
  assert.throws(() => parseDiff(bulk + header("too_many") + replace));
});
