import { Fragment, useState } from "react";
import {
  BookOpen,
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
import { Crop, Dialog, sourceName } from "./common";
import type { DiffFile } from "./diff";
import { Patch } from "./Patch";

const rules = {
  "CDC-01": {
    name: "Область захвата CDC",
    fix: "Верните список захвата status к notification.outbox. Для отдельного аудита используйте согласованный маршрут.",
  },
  "DB-01": {
    name: "Владелец таблицы",
    fix: "Передайте изменение сервису, который владеет таблицей. Используйте его контракт для записи.",
  },
  "WS-01": {
    name: "Клиентские соединения",
    fix: "Перенесите клиентский маршрут WebSocket на компонент, указанный в регламенте. Уберите маршрут из текущего сервиса.",
  },
};

function nextStep(f: Finding) {
  if (f.rule) return rules[f.rule].fix;
  if (f.path)
    return "Согласуйте обратный путь с архитектором и подтвердите условия повторной обработки событий.";
  if (f.file.startsWith("cdc/"))
    return "Предоставьте итоговую конфигурацию захвата без подстановок и подтвердите маршрут доставки с архитектором.";
  if (f.file.endsWith("/update.sql"))
    return "Уточните целевую таблицу и попросите архитектора подтвердить её владельца в реестре.";
  if (f.file.endsWith("/routes.json"))
    return "Приложите явный список маршрутов и передайте его архитектору для проверки.";
  return "Передайте патч и описание затронутых компонентов архитектору.";
}

const status = {
  BLOCK: { title: "Изменение заблокировано", Icon: OctagonX },
  REVIEW: { title: "Требуется ревью", Icon: CircleHelp },
  PASS: { title: "Проверка пройдена", Icon: CheckCircle2 },
};
export function Verdict({ report }: { report: Report }) {
  const { title, Icon } = status[report.verdict];
  return (
    <h1 className="outcome">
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
}: {
  finding: Finding;
  file?: DiffFile;
  open: (s: Source) => void;
}) {
  const { path, sources } = finding;
  if (!path) return null;
  const [capture, publish] = newEdges(file, path);
  const read = sources.find((s) => s.document === "connector-table");
  const write = sources.find((s) => s.document === "delivery-flow");
  const nodes = [
    { Icon: Database, title: "Таблица" },
    { Icon: Workflow, title: "Коннектор" },
    { Icon: Radio, title: "Топик" },
    { Icon: Server, title: "Обработчик" },
  ];
  return (
    <section className="card route">
      <div className="card-title">
        <GitBranch size={18} />
        Обратный путь доставки
      </div>
      <div className="graph">
        {nodes.map(({ Icon, title }, i) => (
          <div className={"node n" + i} key={title}>
            <span>
              <Icon size={15} />
              {title}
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
          <button className="edge e2" onClick={() => open(read)}>
            <span>
              Чтение <ExternalLink size={12} />
            </span>
          </button>
        )}
        {write && (
          <button className="edge e3" onClick={() => open(write)}>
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
}: {
  finding: Finding;
  open: (s: Source) => void;
}) {
  const rule = f.rule && rules[f.rule];
  const proof = ruleSource(f);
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
          <strong>{rule ? "Как исправить" : "Что уточнить"}</strong>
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
                {sourceName(s)}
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
}: {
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
      <div className="stack">
        <Patch
          files={files}
          findings={report.findings}
          selected={index}
          select={select}
        />
        {f?.path && (
          <Route
            finding={f}
            file={files.find((file) => file.path === f.file)}
            open={setProof}
          />
        )}
      </div>
      <aside className="card" tabIndex={-1} id="findings">
        <div className="card-title">
          <ListChecks size={19} />
          {total ? "Замечания" : "Область проверки"}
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
            <Details finding={f} open={setProof} />
          </div>
        ) : (
          <div className="finding">
            <h3>
              <CheckCircle2 size={18} /> Нарушений не найдено
            </h3>
            <p>
              Проверены изменения в показанном патче по доступным правилам Quiz.
              Вывод относится только к этой версии и области {report.scope}.
            </p>
            <p>
              Существующий код и поведение сервисов в рабочей среде не
              проверялись.
            </p>
          </div>
        )}
        <div className="report-foot">
          {report.scope === "TEAM" && (
            <span>
              Вывод TEAM носит справочный характер. Для решения о слиянии нужна
              полная проверка.
            </span>
          )}
          {report.capture_cycle === "ABSENT" && (
            <span>Нового обратного пути не найдено</span>
          )}
          {report.capture_cycle === "UNKNOWN" && (
            <span>Обратный путь не удалось проверить</span>
          )}
          <span>
            Объяснение ·{" "}
            {report.explanation_mode === "MODEL"
              ? "Локальная модель"
              : "Шаблон"}
          </span>
        </div>
      </aside>
      {proof && (
        <Dialog title={sourceName(proof)} onClose={() => setProof(undefined)}>
          <Crop key={proof.id} source={proof} api={api} large />
        </Dialog>
      )}
    </div>
  );
}
