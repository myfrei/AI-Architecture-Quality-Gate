import { useState, useRef, useEffect } from "react";
import {
  ArrowRight,
  ArrowUpFromLine,
  Check,
  ChevronDown,
  FileDiff,
  FileJson2,
  Settings2,
  Workflow,
  GitCompareArrows,
  Play,
  RotateCw,
  ShieldCheck,
  X,
} from "lucide-react";
import { ApiError, type Report } from "./api";
import { curator, errorText, Hash, Notice, Spin, type Session } from "./common";
import {
  asInput,
  comparable,
  execute,
  requestFromJSON,
  versionLabel,
  versionSummary,
} from "./review";
import { stages as stageLabels, recordStage, type Stage } from "./events";
import { Patch } from "./Patch";
import { Result, Verdict } from "./Result";

type Input = ReturnType<typeof asInput>;
export function ReviewDesk({
  session,
  visible,
}: {
  session: Session;
  visible: boolean;
}) {
  const { api, ws, refresh } = session;
  const [examples, setExamples] = useState<Input[]>([]);
  const [input, setInput] = useState<Input>();
  const [loading, setLoading] = useState(true);
  const [examplesFailed, setExamplesFailed] = useState(false);
  const [progress, setProgress] = useState("");
  const [failure, setFailure] = useState("");
  const [output, setOutput] = useState<Report>();
  const [key, setKey] = useState("");
  const upload = useRef<HTMLInputElement>(null);
  const [drag, setDrag] = useState(false);
  const [stages, setStages] = useState<Stage[]>([]);
  const [prior, setPrior] = useState<ReturnType<typeof versionSummary>>();
  useEffect(() => setPrior(undefined), [ws.revision, ws.scope]);
  const busy = !!progress;
  const stale = !!output && output.revision !== ws.revision;
  const report = stale ? undefined : output;

  const load = async () => {
    setLoading(true);
    setExamplesFailed(false);
    setFailure("");
    try {
      const data = (await api.examples()).map(asInput);
      setExamples(data);
      setInput((current) => current ?? data[0]);
    } catch (error) {
      setExamplesFailed(true);
      setFailure(errorText(error));
    } finally {
      setLoading(false);
    }
  };
  useEffect(() => {
    void load();
  }, [api, ws.revision]);
  useEffect(() => {
    if (stale) {
      setOutput(undefined);
      setFailure("Доступная редакция изменилась. Запустите проверку повторно.");
    }
  }, [stale]);

  const choose = (entry: Input) => {
    setOutput(undefined);
    setKey("");
    setFailure("");
    setStages([]);
    setInput(entry);
  };
  async function importFile(file: File) {
    setStages([]);
    setProgress("Чтение файла");
    setExamplesFailed(false);
    setFailure("");
    try {
      if (file.size > 512 * 1024) throw new ApiError(413, "REJECTED");
      choose(
        asInput({
          id: "local",
          request: requestFromJSON(await file.text(), ws.project_id),
        }),
      );
    } catch {
      setOutput(undefined);
      setInput(undefined);
      setKey("");
      setFailure(
        "Проверьте JSON-запрос и выбранный проект. Нужны base_sha, head_sha, task, project_id и текстовый diff. Размер файла до 512 КиБ.",
      );
    } finally {
      setProgress("");
    }
  }

  async function run() {
    if (!input || busy || !ws.revision) return;
    const id = key || crypto.randomUUID();
    setStages([]);
    setProgress("Отправляем патч");
    setFailure("");
    setOutput(undefined);
    setKey("");
    try {
      const result = await execute(api, input, id, setProgress, (stage) =>
        setStages((seen) => recordStage(seen, stage)),
      );
      const latest = await refresh();
      if (result.scope !== latest.scope)
        throw new ApiError(0, "INVALID_RESPONSE");
      setOutput(result);
    } catch (error) {
      if (
        error instanceof ApiError &&
        ["NETWORK", "TIMEOUT"].includes(error.code)
      )
        setKey(id);
      if (error instanceof ApiError && error.code === "STALE")
        await refresh().catch(() => {});
      setFailure(errorText(error));
    } finally {
      setProgress("");
    }
  }

  const request = input?.request;
  const comparison = prior && input && comparable(prior, input.request, ws) && (
    <section className="card comparison">
      <h2 className="card-title">
        <GitCompareArrows size={18} />
        Сравнение версий
        <button
          className="icon-btn"
          aria-label="Закрыть сравнение"
          onClick={() => setPrior(undefined)}
        >
          <X size={16} />
        </button>
      </h2>
      <ol>
        <li>
          <span>Предыдущая</span>
          <strong>{prior.label}</strong>
          <code>{prior.head.slice(0, 9)}</code>
          <b className={prior.verdict}>{prior.verdict}</b>
        </li>
        <li>
          <span>Текущая</span>
          <strong>{versionLabel(input)}</strong>
          <code>{input.request.head_sha.slice(0, 9)}</code>
          {report ? (
            <b className={report.verdict}>{report.verdict}</b>
          ) : (
            <span>{busy ? "Проверяем" : "Нет отчёта"}</span>
          )}
        </li>
      </ol>
    </section>
  );
  const hashes = request && (
    <div className="hashes">
      <Hash label="База" value={request.base_sha} />
      <ArrowRight size={14} />
      <Hash label="Патч" value={request.head_sha} />
    </div>
  );
  if (report && input) {
    const paired = examples.find(
      (e) => e.id === input.compare && e.request.base_sha === request?.base_sha,
    );
    return (
      <>
        <div className="title-row">
          <Verdict report={report} />
          <div className="actions">
            <button className="button" onClick={run}>
              <RotateCw size={16} />
              Повторить
            </button>
            <button
              className="button primary"
              onClick={() => {
                setPrior(versionSummary(input, report));
                choose(paired ?? input);
                window.scrollTo(0, 0);
              }}
            >
              <GitCompareArrows size={17} />
              Проверить другую версию
            </button>
          </div>
        </div>
        <div className="context">
          <strong>
            {input.id === "local"
              ? input.request.task
              : input.id + " · " + (input.title ?? input.request.task)}
          </strong>
          {hashes ??
            (ws.base_sha && <Hash label="База проекта" value={ws.base_sha} />)}
          <span className="muted">
            <ShieldCheck size={16} />
            {report.scope} · ред. {report.revision.slice(0, 10)}
          </span>
        </div>
        {visible && (
          <Result
            key={report.review_id}
            report={report}
            files={input.files}
            api={api}
            stages={stages}
            comparison={comparison}
          />
        )}
      </>
    );
  }

  const hasSelection = input || busy || examples.length > 0 || !ws.revision;
  return (
    <>
      <div className="title-row">
        <h1>Новая проверка</h1>
        {hashes ??
          (ws.base_sha && <Hash label="База проекта" value={ws.base_sha} />)}
      </div>
      {!ws.revision && (
        <Notice>
          Для проверки нужна опубликованная база знаний.{" "}
          {curator(ws) ? (
            <a href="#sources">Перейти к источникам</a>
          ) : (
            "Обратитесь к архитектору."
          )}
        </Notice>
      )}
      {failure && (
        <Notice>
          {failure}{" "}
          {examplesFailed && (
            <button className="bare link" onClick={load} disabled={loading}>
              Загрузить примеры снова
            </button>
          )}
        </Notice>
      )}
      <div className="review-grid">
        <section className="card entry">
          <h2 className="card-title">
            <Settings2 size={18} />
            Параметры проверки
          </h2>
          <div className="entry-fields">
            <div className="chooser">
              {!!examples.length && (
                <>
                  <label htmlFor="example">Пример из проекта</label>
                  <div className="select-wrap">
                    <select
                      id="example"
                      value={input?.id ?? ""}
                      disabled={busy || loading}
                      onChange={(e) => {
                        const next = examples.find(
                          (i) => i.id === e.target.value,
                        );
                        if (next) choose(next);
                      }}
                    >
                      {!input && (
                        <option value="" disabled>
                          Выберите пример
                        </option>
                      )}
                      {input?.id === "local" && (
                        <option value="local">Свой патч</option>
                      )}
                      {examples.map((e) => (
                        <option key={e.id} value={e.id}>
                          {e.id} · {e.title ?? e.request.task}
                        </option>
                      ))}
                    </select>
                    <ChevronDown size={16} />
                  </div>
                </>
              )}
              <input
                id="localPatch"
                ref={upload}
                type="file"
                accept=".json,application/json"
                hidden
                aria-label="JSON-запрос"
                disabled={busy || loading}
                onChange={(e) => {
                  const file = e.target.files?.[0];
                  e.target.value = "";
                  if (file) void importFile(file);
                }}
              />
              {!examples.length && (
                <span className="muted">
                  {input
                    ? input.files.map((file) => file.path).join(", ")
                    : loading
                      ? "Загрузка…"
                      : "Выберите JSON-файл с задачей и изменениями для проекта " +
                        ws.display_name +
                        "."}
                </span>
              )}
              <button
                type="button"
                className={
                  "button upload-json " +
                  (!input && !loading && !examples.length && ws.revision
                    ? "primary "
                    : "") +
                  (drag ? "drag" : "")
                }
                disabled={busy || loading}
                onClick={() => upload.current?.click()}
                onDragOver={(e) => {
                  e.preventDefault();
                  if (!busy && !loading) setDrag(true);
                }}
                onDragLeave={() => setDrag(false)}
                onDrop={(e) => {
                  e.preventDefault();
                  setDrag(false);
                  if (busy || loading) return;
                  const files = e.dataTransfer.files;
                  if (files.length === 1) void importFile(files[0]);
                  else setFailure("Для проверки выберите один JSON-файл.");
                }}
              >
                <ArrowUpFromLine size={17} />
                Загрузить JSON
              </button>
            </div>
            {input && (
              <div>
                <label htmlFor="task">Задача</label>
                <textarea
                  id="task"
                  rows={4}
                  placeholder="Опишите изменение"
                  spellCheck={false}
                  disabled={busy}
                  value={input.request.task}
                  maxLength={2000}
                  onChange={(e) =>
                    choose({
                      ...input,
                      request: { ...input.request, task: e.target.value },
                    })
                  }
                />
              </div>
            )}
            {hasSelection && (
              <button
                className="button primary run"
                disabled={busy || !ws.revision || !request?.task.trim()}
                onClick={run}
              >
                {busy ? (
                  <span role="status">
                    <Spin />
                    {progress}
                  </span>
                ) : key ? (
                  <>
                    <RotateCw size={17} />
                    Продолжить проверку
                  </>
                ) : (
                  <>
                    <Play size={16} />
                    Запустить проверку
                  </>
                )}
              </button>
            )}
          </div>
          <div className="entry-foot">
            <ShieldCheck size={16} />
            Область {ws.scope}
            {ws.revision && (
              <span>
                Ред. <code>{ws.revision.slice(0, 10)}</code>
              </span>
            )}
          </div>
        </section>
        <div className="stack preview">
          {input ? (
            <Patch key={input.request.head_sha} files={input.files} />
          ) : (
            <section className="card patch-help">
              <h2 className="card-title">
                <FileDiff size={18} />
                Изменения в коде
              </h2>
              <div className="empty">
                {loading ? (
                  <Spin />
                ) : (
                  <>
                    <FileJson2 size={35} strokeWidth={1.5} />
                    <h3>Здесь появится патч</h3>
                    <p>
                      Проверьте строки перед отправкой. В JSON нужны
                      идентификатор проекта, задача, обе версии SHA и unified
                      diff.
                    </p>
                  </>
                )}
              </div>
            </section>
          )}
          {comparison}
          {busy && stages.length > 0 && (
            <section className="card live-stages">
              <h2 className="card-title">
                <Workflow size={18} />
                Ход проверки
              </h2>
              <ol className="stage-list">
                {stages.map((s, i) => (
                  <li
                    key={i}
                    aria-current={i === stages.length - 1 ? "step" : undefined}
                  >
                    {i === stages.length - 1 ? <Spin /> : <Check size={15} />}
                    {i === stages.length - 1
                      ? stageLabels[s][0]
                      : stageLabels[s][1]}
                  </li>
                ))}
              </ol>
            </section>
          )}
          {!busy && !loading && (
            <details
              className="request-help"
              key={input ? "patch" : "empty"}
              open={!input}
            >
              <summary>
                <FileJson2 size={16} />
                Как подготовить JSON
                <ChevronDown size={15} />
              </summary>
              <p>
                В каталоге ArchGuard выполните команду, указав путь к пакету
                проекта, имя файла внутри него и новую версию. Готовый{" "}
                <code>change.json</code> перетащите на кнопку «Загрузить JSON».
                Максимальный размер — 512 КиБ.
              </p>
              <pre>
                <code>{`python3 infra/projects.py request "$package" \\
  --path "$path" --after "$after" \\
  --task "$task" > change.json`}</code>
              </pre>
              <p>
                Поле <code>project_id</code> должно совпадать с{" "}
                <code>{ws.project_id}</code>. Команда рассчитает{" "}
                <code>base_sha</code>, <code>head_sha</code> и <code>diff</code>
                .
              </p>
            </details>
          )}
        </div>
      </div>
    </>
  );
}
