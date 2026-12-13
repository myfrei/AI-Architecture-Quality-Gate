export interface DiffRow {
  kind: "add" | "remove" | "context" | "hunk";
  oldLine: number | null;
  newLine: number | null;
  text: string;
  /** Half-open UTF-16 offsets for String.slice on the unmodified text. */
  highlight?: [number, number];
}

export interface DiffFile {
  path: string;
  additions: number;
  deletions: number;
  rows: DiffRow[];
}

const HUNK =
  /^@@ -(\d{1,10})(?:,(\d{1,10}))? \+(\d{1,10})(?:,(\d{1,10}))? @@(?: .*)?$/s;
const INDEX =
  /^index ([0-9a-f]{4,64})\.\.([0-9a-f]{4,64})(?: 100(?:644|755))?$/;

function invalid(): never {
  throw new Error("Проверьте формат unified diff, пути и номера строк.");
}

function safePath(path: string): boolean {
  return (
    path.length <= 256 &&
    path
      .split("/")
      .every(
        (part) =>
          /^[\w.-]+$/.test(part) &&
          ![".", "..", ".git"].includes(part.toLowerCase()),
      )
  );
}

function mark(row: DiffRow, start: number, end: number) {
  if (start >= end) return;
  // A single inserted JSON element should emphasize its value, not the comma or quotes.
  const value = /^,\s*"([\w.-]+)"$/.exec(row.text.slice(start, end))?.[1];
  row.highlight = value ? [end - value.length - 1, end - 1] : [start, end];
}

function highlightChange(before: DiffRow, after: DiffRow) {
  // Compare Unicode code points to avoid splitting emoji that share a surrogate.
  const a = Array.from(before.text);
  const b = Array.from(after.text);
  const limit = Math.min(a.length, b.length);
  let prefix = 0;
  let suffix = 0;
  while (prefix < limit && a[prefix] === b[prefix]) prefix++;
  while (
    prefix + suffix < limit &&
    a[a.length - suffix - 1] === b[b.length - suffix - 1]
  ) {
    suffix++;
  }
  const start = a.slice(0, prefix).join("").length;
  const tail = a.slice(a.length - suffix).join("").length;
  mark(before, start, before.text.length - tail);
  mark(after, start, after.text.length - tail);
}

/** Parse the supported text patch subset. The server verifies the base, context and hashes. */
export function parseDiff(text: string): DiffFile[] {
  if (
    typeof text !== "string" ||
    text.length > 65_536 ||
    !text.endsWith("\n") ||
    /[\u0000\r\uD800-\uDFFF]/u.test(text) ||
    new TextEncoder().encode(text).length > 65_536
  )
    invalid();

  const lines = text.slice(0, -1).split("\n");
  const files: DiffFile[] = [];
  let pos = 0;
  let changes = 0;
  const take = () => lines[pos++] ?? invalid();

  while (pos < lines.length) {
    if (files.length >= 20) invalid();
    const git = lines[pos]?.startsWith("diff --git ") ? take() : null;
    if (git && lines[pos]?.startsWith("index ")) {
      const match = INDEX.exec(take());
      if (!match || match.slice(1).some((hash) => /^0+$/.test(hash))) invalid();
    }
    const header = take();
    const path = header.slice(6);
    if (
      !header.startsWith("--- a/") ||
      !safePath(path) ||
      files.some((f) => f.path === path) ||
      take() !== "+++ b/" + path ||
      (git && git !== "diff --git a/" + path + " b/" + path)
    )
      invalid();

    const file: DiffFile = { path, additions: 0, deletions: 0, rows: [] };
    let oldEnd = 0;
    let newEnd = 0;
    while (lines[pos]?.startsWith("@@ ")) {
      const title = take();
      const hunk = HUNK.exec(title);
      if (!hunk) invalid();
      const oldSize = Number(hunk[2] ?? 1);
      const newSize = Number(hunk[4] ?? 1);
      // A zero-size range starts just after the numbered line.
      let old = Number(hunk[1]) - (oldSize ? 1 : 0);
      let next = Number(hunk[3]) - (newSize ? 1 : 0);
      if (old < oldEnd || old - oldEnd !== next - newEnd) invalid();
      oldEnd = old + oldSize;
      newEnd = next + newSize;
      file.rows.push({
        kind: "hunk",
        text: title,
        oldLine: null,
        newLine: null,
      });

      const original: string[] = [];
      const updated: string[] = [];
      const removed: DiffRow[] = [];
      const added: DiffRow[] = [];
      function finishBlock() {
        // Unequal block sizes make a line-to-line pairing ambiguous.
        if (removed.length === added.length) {
          removed.forEach((row, i) => highlightChange(row, added[i]!));
        }
        removed.length = added.length = 0;
      }

      // Consume rows by count so a code line beginning with --- cannot open another file.
      while (old < oldEnd || next < newEnd) {
        const line = take();
        const marker = line[0];
        if (marker !== "+" && marker !== "-" && marker !== " ") invalid();
        const row: DiffRow = {
          kind: marker === "+" ? "add" : marker === "-" ? "remove" : "context",
          oldLine: marker === "+" ? null : ++old,
          newLine: marker === "-" ? null : ++next,
          text: line.slice(1),
        };
        if (old > oldEnd || next > newEnd) invalid();
        if (row.oldLine !== null) original.push(row.text);
        if (row.newLine !== null) updated.push(row.text);
        if (row.kind === "context") {
          finishBlock();
        } else {
          if (++changes > 500) invalid();
          if (row.kind === "add") {
            added.push(row);
            file.additions++;
          } else {
            removed.push(row);
            file.deletions++;
          }
        }
        file.rows.push(row);
      }
      finishBlock();
      if (
        oldSize === newSize &&
        original.every((line, i) => line === updated[i])
      )
        invalid();
    }
    if (!file.rows.length) invalid();
    files.push(file);
  }
  return files;
}

/** Resolve the server's target line, including deletion-only hunks without visible context. */
export function findDiffRow(file: DiffFile, line: number): number {
  if (!Number.isSafeInteger(line) || line < 1) return -1;
  const index = file.rows.findIndex((row) => row.newLine === line);
  if (index >= 0 || file.additions > 0) return index;
  // FileChange.target_line clamps the first deleted line to the new EOF.
  const first = file.rows.findIndex((row) => row.kind === "remove");
  const removed = file.rows[first]?.oldLine;
  return removed === line || removed === line + 1 ? first : -1;
}
