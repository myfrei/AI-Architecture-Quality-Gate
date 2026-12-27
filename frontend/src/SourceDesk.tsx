import { useState, useRef, useEffect } from "react";
import {
  ArrowRight,
  BookOpen,
  Check,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  CircleAlert,
  BookCheck,
  FileImage,
  FileText,
  ScanText,
  Upload,
  Undo2,
} from "lucide-react";
import { ApiError, type Draft } from "./api";
import { Crop, errorText, Notice, pause, Spin, type Session } from "./common";

type Entry = { file: string; draft?: Draft; error?: string };
type Entries = Record<string, Entry>;
const isRevision = (v: string) =>
  /^[1-9][0-9]{0,9}$/.test(v) && Number(v) <= 2147483647;

export function SourceDesk({
  session,
  visible,
}: {
  session: Session;
  visible: boolean;
}) {
  const { ws, api, refresh } = session;
  const documents = ws.draft!.sources;
  const factsOf = (batch: Entries) =>
    documents.flatMap((d) => batch[d.id]?.draft?.candidates ?? []);

  const factPanel = useRef<HTMLElement>(null);
  const picker = useRef<HTMLInputElement>(null);
  const activeImport = useRef<AbortController | null>(null);
  useEffect(() => () => activeImport.current?.abort(), []);
  const target = useRef<string>("");
  const [revision, setRevision] = useState("1");
  const [drag, setDrag] = useState(false);
  const [entries, setEntries] = useState<Entries>({});
  const [current, setCurrent] = useState("");
  const [loaded, setLoaded] = useState("");
  const [ok, setOk] = useState<Set<string>>(new Set());
  const [complete, setComplete] = useState(false);
  const [base, setBase] = useState<string | null>();
  const [progress, setProgress] = useState("");
  const [failure, setFailure] = useState("");
  const [published, setPublished] = useState<string>();
  const facts = factsOf(entries);
  const index = Math.max(
    0,
    facts.findIndex((f) => f.id === current),
  );
  const fact = facts[index];
  const count = facts.filter((f) => ok.has(f.id)).length;
  const ready =
    documents.every((d) => entries[d.id]?.draft) &&
    count === facts.length &&
    facts.length > 0;
  const publishedNow = published && ws.active_snapshot_id === published;
  const stale =
    base !== undefined && base !== ws.active_snapshot_id && !progress;
  const busy = !!progress;
  const locked = busy || stale;
  useEffect(() => {
    if (!visible || busy || stale) setLoaded("");
  }, [visible, busy, stale]);
  function revealFacts() {
    const panel = factPanel.current;
    if (
      panel?.checkVisibility() &&
      window.matchMedia("(max-width: 890px)").matches
    ) {
      panel.focus({ preventScroll: true });
      panel.scrollIntoView({ block: "start" });
    }
  }
  const choose = (key = "") => {
    target.current = key;
    if (picker.current) {
      picker.current.multiple = !key;
      picker.current.click();
    }
  };

  async function upload(files: File[], key: string, registered = false) {
    if (locked || (!registered && (!files.length || !isRevision(revision))))
      return;
    const items = registered
      ? documents.map((doc) => ({ file: undefined, doc }))
      : files.map((file) => ({
          file,
          doc: documents.find((d) =>
            key
              ? d.id === key
              : file.name.toLowerCase() === d.file.toLowerCase(),
          ),
        }));
    if (
      items.some(
        (i) =>
          !i.doc ||
          (i.file &&
            !i.file.name
              .toLowerCase()
              .endsWith("." + i.doc.format.toLowerCase())),
      ) ||
      new Set(items.map((i) => i.doc?.id)).size !== items.length
    ) {
      setFailure(
        "Для комплекта нужны уникальные имена из списка. Чтобы выбрать файл с другим именем, используйте кнопку загрузки в строке документа.",
      );
      return;
    }
    const batch = { ...entries };
    const confirmed = new Set(ok);
    for (const { file, doc } of items) {
      const id = doc!.id;
      batch[id]?.draft?.candidates.forEach((c) => confirmed.delete(c.id));
      batch[id] = { file: file?.name ?? doc!.file };
    }
    setFailure("");
    setPublished(undefined);
    setOk(confirmed);
    setLoaded("");
    setEntries({ ...batch });
    setComplete(false);
    setBase(ws.active_snapshot_id ?? null);
    const controller = new AbortController();
    activeImport.current = controller;
    for (const { file, doc } of items) {
      const { id, scope } = doc!;
      const options = {
        signal: controller.signal,
        onBusy: () =>
          setProgress("Обработчик занят. Повторяем попытку · " + id),
      };
      setProgress("Распознавание · " + id);
      try {
        const draft = file
          ? await api.upload(file, id, scope, Number(revision), options)
          : await api.registered(id, doc!.revision, ws.draft!.version, options);
        if (draft.status === "PENDING" && draft.candidates.length)
          batch[id] = { file: file?.name ?? doc!.file, draft };
        else
          batch[id] = {
            file: file?.name ?? doc!.file,
            error: "Не удалось извлечь все факты. Проверьте документ.",
          };
      } catch (error) {
        if (error instanceof DOMException && error.name === "AbortError")
          return;
        batch[id] = { file: file?.name ?? doc!.file, error: errorText(error) };
        if (error instanceof ApiError && error.status === 429) {
          setFailure(
            "Распознавание остановлено. Загрузите оставшиеся документы позже.",
          );
          setEntries({ ...batch });
          break;
        }
      }
      setEntries({ ...batch });
    }
    activeImport.current = null;
    const pending = factsOf(batch).find((f) => !confirmed.has(f.id));
    setCurrent(pending?.id ?? "");
    if (pending && items.every(({ doc }) => batch[doc!.id]?.draft))
      revealFacts();
    setProgress("");
  }
  function toggle() {
    if (!fact || locked || loaded !== fact.id) return;
    const next = new Set(ok);
    if (next.has(fact.id)) next.delete(fact.id);
    else {
      next.add(fact.id);
      const pending = [
        ...facts.slice(index + 1),
        ...facts.slice(0, index),
      ].find((f) => !next.has(f.id));
      if (pending) setCurrent(pending.id);
    }
    setOk(next);
    setComplete(false);
  }
  function reset() {
    setEntries({});
    setOk(new Set());
    setFailure("");
    setComplete(false);
    setCurrent("");
    setLoaded("");
    setBase(undefined);
    setRevision("1");
  }
  async function publish() {
    if (!ready || !complete || locked || base === undefined) return;
    setProgress("Публикация");
    setFailure("");
    try {
      const start = Date.now();
      let snap = await api.publish(
        base,
        documents.map((d) => entries[d.id].draft!.import_id),
        facts.map((f) => f.id),
        ws.draft!.version,
      );
      while (snap.status === "BUILDING") {
        setProgress("Построение индексов");
        if (Date.now() - start > 180000) throw new ApiError(0, "TIMEOUT");
        await pause(1500);
        snap = await api.snapshot(snap.snapshot_id);
      }
      if (snap.status !== "ACTIVE") {
        setFailure(
          "Редакция не активирована. Проверьте документы и состояние индексов.",
        );
        return;
      }
      const latest = await refresh();
      if (snap.snapshot_id !== latest.active_snapshot_id)
        throw new ApiError(409, "STALE");
      reset();
      setPublished(snap.snapshot_id);
      if (factPanel.current?.checkVisibility()) window.scrollTo(0, 0);
    } catch (error) {
      setFailure(errorText(error));
      if (error instanceof ApiError && error.status === 409)
        await refresh().catch(() => {});
    } finally {
      setProgress("");
    }
  }

  return (
    <div className="source-screen">
      <h1>Источники знаний</h1>
      {publishedNow && (
        <div className="notice success" role="status">
          <CheckCircle2 size={18} />
          Редакция опубликована{" "}
          <a href="#review">
            К проверке <ArrowRight size={15} />
          </a>
        </div>
      )}
      {stale && (
        <Notice>
          Активная редакция сменилась. Соберите комплект заново.{" "}
          <button className="bare link" onClick={reset}>
            Сбросить выбор
          </button>
        </Notice>
      )}
      {failure && <Notice>{failure}</Notice>}
      <div className="source-layout">
        <section className="card source-list">
          <div className="card-title">
            <BookOpen size={18} />
            <h2>Документы</h2>
            <span className="total" title="Распознанные документы">
              {documents.filter((d) => entries[d.id]?.draft).length} /{" "}
              {documents.length}
            </span>
          </div>
          <div className="uploader">
            <button
              className="button package"
              disabled={locked}
              onClick={() => void upload([], "", true)}
            >
              <ScanText size={17} />
              Распознать пакет проекта
            </button>
            <label>
              Редакция своих файлов
              <input
                type="number"
                value={revision}
                onChange={(e) => setRevision(e.target.value)}
                min="1"
                max="2147483647"
                disabled={locked}
              />
            </label>
            {!isRevision(revision) && (
              <Notice>Укажите целое число от 1 до 2147483647.</Notice>
            )}
            <input
              type="file"
              aria-label="Документы проекта"
              accept=".png,.pdf"
              multiple
              hidden
              ref={picker}
              onChange={(e) => {
                const files = Array.from(e.target.files ?? []);
                e.target.value = "";
                void upload(files, target.current);
              }}
            />
            <button
              className={"drop-docs " + (drag ? "drag" : "")}
              disabled={locked || !isRevision(revision)}
              onClick={() => choose()}
              onDragOver={(e) => {
                e.preventDefault();
                setDrag(true);
              }}
              onDragLeave={() => setDrag(false)}
              onDrop={(e) => {
                e.preventDefault();
                setDrag(false);
                void upload(Array.from(e.dataTransfer.files), "");
              }}
            >
              <Upload size={20} />
              <span>
                Выберите или перетащите файлы
                <small>PNG или PDF · до 10 МиБ каждый</small>
              </span>
            </button>
          </div>
          {documents.map((d) => {
            const row = entries[d.id];
            const facts = row?.draft?.candidates ?? [];
            const approved = facts.filter((c) => ok.has(c.id)).length;
            const Icon = row?.error
              ? CircleAlert
              : facts.length && approved === facts.length
                ? CheckCircle2
                : d.format === "PNG"
                  ? FileImage
                  : FileText;
            return (
              <div
                key={d.id}
                className={
                  "doc-row " +
                  (fact?.source.document === d.id ? "selected" : "") +
                  (row?.error ? " failed" : "")
                }
              >
                <button
                  aria-current={
                    fact?.source.document === d.id ? "true" : undefined
                  }
                  disabled={!facts.length || locked}
                  onClick={() => {
                    setCurrent(
                      (facts.find((f) => !ok.has(f.id)) ?? facts[0]).id,
                    );
                    revealFacts();
                  }}
                >
                  <Icon size={18} />
                  <span>
                    {d.name}
                    <small>
                      {row?.file ?? d.file.toLowerCase()} · {d.scope}{" "}
                      {facts.length > 0 && "· ред. " + facts[0].source.revision}
                    </small>
                  </span>
                  {facts.length > 0 && (
                    <code>
                      {approved}/{facts.length}
                    </code>
                  )}
                </button>
                <button
                  className="icon-btn"
                  title={"Загрузить " + d.id}
                  aria-label={"Загрузить " + d.id}
                  disabled={locked || !isRevision(revision)}
                  onClick={() => choose(d.id)}
                >
                  <Upload size={16} />
                </button>
                {row?.error && <small role="alert">{row.error}</small>}
              </div>
            );
          })}
        </section>
        <div className="stack">
          <section
            className="card facts"
            tabIndex={-1}
            ref={factPanel}
            aria-label="Сверка фактов"
          >
            <div className="card-title">
              <ScanText size={19} />
              <h2>Сверка фактов</h2>
              {fact && (
                <div className="pager">
                  <button
                    className="icon-btn"
                    aria-label="Предыдущий факт"
                    disabled={!index || locked}
                    onClick={() => setCurrent(facts[index - 1].id)}
                  >
                    <ChevronLeft size={16} />
                  </button>
                  <span>
                    {index + 1} / {facts.length}
                  </span>
                  <button
                    className="icon-btn"
                    aria-label="Следующий факт"
                    disabled={index === facts.length - 1 || locked}
                    onClick={() => setCurrent(facts[index + 1].id)}
                  >
                    <ChevronRight size={16} />
                  </button>
                </div>
              )}
            </div>
            {busy ? (
              <div className="empty" role="status">
                <Spin />
                {progress}
              </div>
            ) : !fact || stale ? (
              <div className="empty">
                <ScanText size={36} strokeWidth={1.5} />
                <h3>Сверьте факты с оригиналами</h3>
                <p>
                  Выберите пакет проекта или загрузите документы. Сравните
                  каждый факт с вырезкой перед публикацией.
                </p>
              </div>
            ) : (
              <>
                <div className="assertion" aria-live="polite">
                  <small>
                    {api.label(fact.source.document, true)} · стр.{" "}
                    {fact.source.page}
                  </small>
                  <code>{fact.assertion}</code>
                </div>
                {visible && (
                  <Crop
                    key={fact.id}
                    api={api}
                    source={fact.source}
                    onLoad={() => setLoaded(fact.id)}
                  />
                )}
                <div className="confirm-row">
                  <span aria-live="polite">
                    <progress
                      aria-label="Подтверждено фактов"
                      value={count}
                      max={facts.length}
                    />
                    Подтверждено{" "}
                    <strong>
                      {count} из {facts.length}
                    </strong>
                  </span>
                  <button
                    className={"button " + (!ok.has(fact.id) ? "primary" : "")}
                    disabled={loaded !== fact.id || locked}
                    onClick={toggle}
                  >
                    {ok.has(fact.id) ? (
                      <>
                        <Undo2 size={16} />
                        Отменить подтверждение
                      </>
                    ) : (
                      <>
                        <Check size={17} />
                        Подтвердить факт
                      </>
                    )}
                  </button>
                </div>
              </>
            )}
          </section>
          {facts.length > 0 && !stale && (
            <label className="card complete">
              <input
                type="checkbox"
                checked={complete}
                disabled={!ready || locked}
                onChange={(e) => setComplete(e.target.checked)}
              />
              {documents.some((doc) => doc.role === "delivery-flow")
                ? "Подтверждаю полноту реестров подписок и записи данных для этой редакции."
                : "Подтверждаю полноту источников и правильность извлечённых фактов."}
            </label>
          )}
        </div>
      </div>
      <button
        className="button primary"
        disabled={!ready || !complete || locked}
        onClick={publish}
      >
        <BookCheck size={18} />
        Опубликовать редакцию
      </button>
    </div>
  );
}
