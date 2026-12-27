import { Fragment, useState } from "react";
import { FileCode2, MessageSquareWarning, WrapText } from "lucide-react";
import { findDiffRow, type DiffFile, type DiffRow } from "./diff";
import type { Finding } from "./api";

// Prefer breaks between JSON elements instead of splitting identifiers on narrow screens.
function wrap(text: string) {
  if (text.length > 512) return text;
  return text.split(/(?<=,)/).map((part, i) => (
    <Fragment key={i}>
      {i > 0 && <wbr />}
      {part}
    </Fragment>
  ));
}
function Line({ row }: { row: DiffRow }) {
  const { text, highlight } = row;
  if (!highlight) return <>{wrap(text)}</>;
  const [a, b] = highlight;
  return (
    <>
      {wrap(text.slice(0, a))}
      <wbr />
      <mark>{wrap(text.slice(a, b))}</mark>
      {wrap(text.slice(b))}
    </>
  );
}

export function Patch({
  files,
  findings = [],
  selected,
  select,
}: {
  files: DiffFile[];
  findings?: Finding[];
  selected?: number;
  select?: (i: number) => void;
}) {
  const [unwrapped, setUnwrapped] = useState<Set<string>>(new Set());
  function toggle(path: string) {
    setUnwrapped((prior) => {
      const next = new Set(prior);
      if (next.has(path)) next.delete(path);
      else next.add(path);
      return next;
    });
  }
  return (
    <div className="patches">
      {files.map((file) => {
        const links = new Map<number, number>();
        const singleLine = unwrapped.has(file.path);
        findings.forEach((finding, i) => {
          if (finding.file !== file.path) return;
          const row = findDiffRow(file, finding.line);
          if (!links.has(row) || selected === i) links.set(row, i);
        });
        return (
          <section className="card patch" key={file.path}>
            <div className="card-title">
              <FileCode2 size={17} />
              <code>{file.path}</code>
              <span className="counts">
                <span>+{file.additions}</span>
                <span>−{file.deletions}</span>
              </span>
              <button
                type="button"
                className="icon-btn wrap-btn"
                title={
                  singleLine
                    ? "Переносить длинные строки"
                    : "Оставить строки целиком"
                }
                aria-label={"Перенос строк в " + file.path}
                aria-pressed={!singleLine}
                onClick={() => toggle(file.path)}
              >
                <WrapText size={17} />
              </button>
            </div>
            <div className={"diff-body" + (singleLine ? " no-wrap" : "")}>
              {file.rows.map((row, i) => {
                const link = links.get(i);
                const content = (
                  <>
                    <span className="number">{row.oldLine}</span>
                    <span className="number">{row.newLine}</span>
                    <span className="sign">
                      {row.kind === "add"
                        ? "+"
                        : row.kind === "remove"
                          ? "−"
                          : ""}
                    </span>
                    <code>
                      <Line row={row} />
                    </code>
                  </>
                );
                const cls = "diff-line " + row.kind;
                return link === undefined ? (
                  <div key={i} className={cls}>
                    {content}
                  </div>
                ) : (
                  <button
                    key={i}
                    className={cls}
                    aria-pressed={link === selected}
                    title="Перейти к замечанию"
                    onClick={() => select?.(link)}
                  >
                    {content}
                    <MessageSquareWarning size={16} />
                  </button>
                );
              })}
            </div>
          </section>
        );
      })}
    </div>
  );
}
