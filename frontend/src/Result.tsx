import { Fragment, useEffect, useRef, useState, type ReactNode } from "react";
import { stages as stageLabels, type Stage } from "./events";
import {
  BookOpen,
  ChevronDown,
  CornerDownRight,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  CircleHelp,
  Database,
  ExternalLink,
  FileText,
  GitBranch,
  ListChecks,
  OctagonX,
  Radio,
  Server,
  Workflow,
} from "lucide-react";
import {
  ruleSource,
  type Api,
  type Finding,
  type Report,
  type Source,
} from "./api";
import { Crop, Dialog } from "./common";
import type { DiffFile } from "./diff";
import { Patch } from "./Patch";

const rules = {
  "CDC-01": {
    name: "Область захвата CDC",
    fix: "Уберите новую таблицу из захвата или согласуйте её добавление с владельцем правила CDC.",
  },
  "DB-01": {
    name: "Владелец таблицы",
    fix: "Записывайте данные через API сервиса, которому принадлежит таблица.",
  },
  "WS-01": {
    name: "Клиентские соединения",
    fix: "Перенесите маршрут WebSocket на шлюз из регламента.",
  },
};

function nextStep(f: Finding) {
  if (f.rule && f.outcome === "VIOLATION") return rules[f.rule].fix;
  if (f.path)
    return "Согласуйте обратный путь с архитектором и подтвердите условия повторной обработки событий.";
  return "Передайте патч и описание затронутых компонентов архитектору.";
}

const status = {
  BLOCK: { title: "Изменение заблокировано", Icon: OctagonX },
  REVIEW: { title: "Нужна ручная проверка", Icon: CircleHelp },
  PASS: { title: "Проверка пройдена", Icon: CheckCircle2 },
};
export function Verdict({ report }: { report: Report }) {
  const { title, Icon } = status[report.verdict];
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    if (
      heading.current?.checkVisibility() &&
      !document.querySelector("dialog[open]")
    ) {
      heading.current.focus({ preventScroll: true });
      window.scrollTo(0, 0);
    }
  }, [report.review_id]);
  return (
    <h1 className="outcome" tabIndex={-1} ref={heading}>
      <span className={"pill " + report.verdict}>
        <Icon size={18} />
        {report.verdict}
      </span>
      {title}
    </h1>
  );
}

// The public path is authoritative. Mark only additions visible in a complete one-line config.
function newEdges(file: DiffFile | undefined, path: string[]) {
  if (!file || file.additions !== 1 || file.deletions !== 1) return [];
  try {
    const before = JSON.parse(file.rows.find((r) => r.kind === "remove")!.text);
    const after = JSON.parse(file.rows.find((r) => r.kind === "add")!.text);
    return [
      Array.isArray(before.include) &&
        !before.include.includes(path[0]) &&
        after.include.includes(path[0]),
      typeof before.topic === "string" &&
        before.topic !== path[2] &&
        after.topic === path[2],
    ];
  } catch {
    return [];
  }
}

function Route({
  finding,
  file,
  open,
  api,
}: {
  api: Api;
  finding: Finding;
  file?: DiffFile;
  open: (s: Source) => void;
}) {
  const { path, sources } = finding;
  if (!path) return null;
  const [capture, publish] = newEdges(file, path);
  const read = sources.find((s) =>
    api.documents.some(
      (d) => d.id === s.document && d.role === "connector-table",
    ),
  );
  const write = sources.find((s) =>
    api.documents.some(
      (d) => d.id === s.document && d.role === "delivery-flow",
    ),
  );
  const nodes = [
    { Icon: Database, title: "Таблица" },
    { Icon: Workflow, title: "Коннектор" },
    { Icon: Radio, title: "Топик" },
    { Icon: Server, title: "Обработчик" },
  ];
  return (
    <section className="card route">
      <h2 className="card-title">
        <GitBranch size={18} />
        Обратный путь доставки
      </h2>
      <div
        className="graph"
        role="group"
        aria-label="Связи от захвата таблицы до повторной записи"
      >
        {nodes.map(({ Icon, title }, i) => (
          <div className={"node n" + i} key={title}>
            <span>
              <Icon size={15} />
              {title}
              <span className="node-id" aria-hidden="true">
                0{i + 1}
              </span>
            </span>
            <code>
              {path[i].split(/(?<=\.)/).map((part, j) => (
                <Fragment key={j}>
                  {j > 0 && <wbr />}
                  {part}
                </Fragment>
              ))}
            </code>
          </div>
        ))}
        <div className={"edge e0" + (capture ? " added" : "")}>
          <span>{capture ? "+ Захват" : "Захват"}</span>
        </div>
        <div className={"edge e1" + (publish ? " added" : "")}>
          <span>{publish ? "+ Публикация" : "Публикация"}</span>
        </div>
        {read && (
          <button
            className="edge e2"
            title="Открыть источник подписки"
            onClick={() => open(read)}
          >
            <span>
              Чтение <ExternalLink size={12} />
            </span>
          </button>
        )}
        {write && (
          <button
            className="edge e3"
            title="Открыть источник записи"
            onClick={() => open(write)}
          >
            <span>
              Запись <ExternalLink size={12} />
            </span>
          </button>
        )}
      </div>
      <p>
        Путь возвращается в <code>{path[4]}</code>. Повторная обработка зависит
        от поведения потребителя.
      </p>
    </section>
  );
}

function Details({
  finding: f,
  open,
  api,
}: {
  api: Api;
  finding: Finding;
  open: (s: Source) => void;
}) {
  const rule = f.rule && rules[f.rule];
  const proof = ruleSource(f, api.documents);
  return (
    <>
      <div className="finding">
        <button
          className="location bare"
          onClick={() =>
            document
              .querySelector<HTMLButtonElement>(".diff-line[aria-pressed=true]")
              ?.focus()
          }
        >
          {f.file} · строка {f.line}
        </button>
        <h3>
          {rule && proof ? (
            <button className="bare rule" onClick={() => open(proof)}>
              {f.rule}
              <ExternalLink size={13} />
            </button>
          ) : null}
          {rule ? rule.name : "Недостаточно данных для решения"}
        </h3>
        <p>{f.reason}</p>
        <div className="advice">
          <strong>
            <CornerDownRight size={16} />
            {rule && f.outcome === "VIOLATION"
              ? "Как исправить"
              : "Что уточнить"}
          </strong>
          <p>{nextStep(f)}</p>
        </div>
      </div>
      {f.sources.length > 0 && (
        <div className="evidence">
          <h3>
            <BookOpen size={16} />
            Основания
          </h3>
          {f.sources.map((s) => (
            <button key={s.id} onClick={() => open(s)}>
              <FileText size={18} />
              <span>
                {api.label(s.document)}
                <small>
                  {s.document} · ред. {s.revision} · стр. {s.page}
                </small>
              </span>
              <ChevronRight size={16} />
            </button>
          ))}
        </div>
      )}
    </>
  );
}

export function Result({
  report,
  files,
  api,
  stages,
  comparison,
}: {
  stages: Stage[];
  comparison?: ReactNode;
  report: Report;
  files: DiffFile[];
  api: Api;
}) {
  const [index, setIndex] = useState(0);
  const [proof, setProof] = useState<Source>();
  const f = report.findings[index];
  const total = report.findings.length;
  const select = (i: number) => {
    setIndex(i);
    document.getElementById("findings")?.focus();
  };
  return (
    <div className="result-layout">
      <Patch
        files={files}
        findings={report.findings}
        selected={index}
        select={select}
      />
      <aside className="card" tabIndex={-1} id="findings">
        <div className="card-title">
          <ListChecks size={19} />
          <h2>{total ? "Замечания" : "Область проверки"}</h2>
          {total > 1 && (
            <div className="pager">
              <button
                className="icon-btn"
                aria-label="Предыдущее замечание"
                disabled={index === 0}
                onClick={() => setIndex(index - 1)}
              >
                <ChevronLeft size={16} />
              </button>
              <span>
                {index + 1} / {total}
              </span>
              <button
                className="icon-btn"
                aria-label="Следующее замечание"
                disabled={index === total - 1}
                onClick={() => setIndex(index + 1)}
              >
                <ChevronRight size={16} />
              </button>
            </div>
          )}
        </div>
        {f ? (
          <div aria-live="polite">
            <Details finding={f} api={api} open={setProof} />
          </div>
        ) : (
          <div className="finding passed">
            <h3>
              <CheckCircle2 size={20} />
              Новых нарушений нет
            </h3>
            <p>Проверены изменения по правилам, доступным в {report.scope}.</p>
            <p>
              Проверка не охватывает остальной код и работу сервисов в среде
              исполнения.
            </p>
          </div>
        )}
        <div className="report-foot">
          {report.scope === "TEAM" && (
            <span>
              Перед слиянием попросите архитектора проверить патч в FULL.
            </span>
          )}
          {report.capture_cycle === "ABSENT" && (
            <span>Нового обратного пути не найдено</span>
          )}
          {report.capture_cycle === "UNKNOWN" && (
            <span>Обратный путь не удалось проверить</span>
          )}
          <span>
            Пояснение ·{" "}
            {report.explanation_mode === "MODEL"
              ? "Локальная модель"
              : "Шаблон"}
          </span>
        </div>
      </aside>
      <div className="stack analysis">
        {comparison}
        {f?.path && (
          <Route
            finding={f}
            file={files.find((file) => file.path === f.file)}
            api={api}
            open={setProof}
          />
        )}
        {stages.length > 0 && (
          <details className="history">
            <summary>
              <Workflow size={16} />
              Этапы проверки
              <ChevronDown size={16} />
            </summary>
            <ol className="stage-list">
              {stages.map((s, i) => (
                <li key={i}>
                  <span>{i + 1}</span>
                  {stageLabels[s][1]}
                </li>
              ))}
            </ol>
            {stages.at(-1) !== "guard" && (
              <p className="muted">
                Получена только часть событий. Итог загружен отдельно.
              </p>
            )}
          </details>
        )}
      </div>
      {proof && (
        <Dialog
          title={api.label(proof.document)}
          onClose={() => setProof(undefined)}
        >
          <Crop key={proof.id} source={proof} api={api} large />
        </Dialog>
      )}
    </div>
  );
}
