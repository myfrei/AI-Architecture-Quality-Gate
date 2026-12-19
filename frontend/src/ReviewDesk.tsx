import { useState, useRef, useEffect } from "react";
import {
  ArrowRight,
  ArrowUpFromLine,
  GitCompareArrows,
  Play,
  RotateCw,
  ShieldCheck,
} from "lucide-react";
import { ApiError, type Report } from "./api";
import { curator, errorText, Hash, Notice, Spin, type Session } from "./common";
import { asInput, execute, requestFromJSON } from "./review";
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
    setInput(entry);
  };
  async function importFile(file: File) {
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
    setProgress("Отправляем патч");
    setFailure("");
    setOutput(undefined);
    setKey("");
    try {
      const result = await execute(api, input, id, setProgress);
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
              onClick={() => choose(paired ?? input)}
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
        {visible && <Result report={report} files={input.files} api={api} />}
      </>
    );
  }

  return (
    <>
      <div className="title-row">
        <h1>Новая проверка</h1>
        {(input || busy || examples.length > 0 || !ws.revision) && (
          <button
            className="button primary"
            disabled={busy || !ws.revision || !request?.task.trim()}
            onClick={run}
          >
            {busy ? (
              <span role="status">
                <Spin /> {progress}
              </span>
            ) : key ? (
              <>
                <RotateCw size={16} />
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
      {!ws.revision && (
        <Notice>
          Проверка станет доступна после публикации базы знаний.{" "}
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
      <div className="card entry">
        <div className="entry-grid">
          <div>
            <label htmlFor={examples.length ? "example" : "localPatch"}>
              {examples.length ? "Изменение" : "Патч"}
            </label>
            <div className="chooser">
              {examples.length || loading ? (
                <select
                  id="example"
                  value={input?.id ?? ""}
                  disabled={busy || loading || !examples.length}
                  onChange={(e) => {
                    const entry = examples.find((i) => i.id === e.target.value);
                    if (entry) choose(entry);
                  }}
                >
                  {!input && (
                    <option value="" disabled>
                      {loading ? "Загрузка…" : "Выберите пример"}
                    </option>
                  )}
                  {input?.id === "local" && (
                    <option value="local">Свой патч</option>
                  )}
                  {examples.map((e) => (
                    <option value={e.id} key={e.id}>
                      {e.id} · {e.title ?? e.request.task}
                    </option>
                  ))}
                </select>
              ) : (
                <span className="muted">
                  {input
                    ? input.files.map((file) => file.path).join(", ")
                    : "Запрос с описанием задачи и патчем, до 512 КиБ"}
                </span>
              )}
              <input
                id="localPatch"
                ref={upload}
                type="file"
                accept=".json,application/json"
                hidden
                aria-label="JSON-запрос"
                onChange={(e) => {
                  const file = e.target.files?.[0];
                  e.target.value = "";
                  if (file) void importFile(file);
                }}
              />
              <button
                className={
                  input || loading || !ws.revision ? "button" : "button primary"
                }
                disabled={busy || loading}
                onClick={() => upload.current?.click()}
              >
                <ArrowUpFromLine size={16} />
                Загрузить JSON
              </button>
            </div>
          </div>
          {input && (
            <div>
              <label htmlFor="task">Задача</label>
              <textarea
                id="task"
                rows={2}
                placeholder="Опишите изменение"
                spellCheck={false}
                disabled={busy}
                value={request?.task ?? ""}
                maxLength={2000}
                onChange={(e) => {
                  if (input)
                    choose({
                      ...input,
                      request: { ...input.request, task: e.target.value },
                    });
                }}
              />
            </div>
          )}
        </div>
        <div className="entry-foot">
          {hashes ??
            (ws.base_sha && <Hash label="База проекта" value={ws.base_sha} />)}
          <span className="muted">
            <ShieldCheck size={16} />
            Область {ws.scope}
            {ws.revision && " · ред. " + ws.revision.slice(0, 10)}
          </span>
        </div>
      </div>
      {input && <Patch files={input.files} />}
    </>
  );
}
