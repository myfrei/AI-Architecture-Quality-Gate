import { useEffect, useRef, useState, type ReactNode } from "react";
import {
  AlertCircle,
  Check,
  Copy,
  LoaderCircle,
  X,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import { ApiError, type Api, type Source, type Workspace } from "./api";

export interface Session {
  api: Api;
  ws: Workspace;
  refresh: () => Promise<Workspace>;
}
export function curator(ws: Workspace) {
  return (
    ws.scope === "FULL" &&
    ws.capabilities.includes("import") &&
    ws.capabilities.includes("publish") &&
    ws.active_snapshot_id !== undefined
  );
}

export const documents = [
  { id: "adr-cdc", name: "Правило захвата CDC", format: "PNG", scope: "TEAM" },
  {
    id: "connector-table",
    name: "Подписки на топики",
    format: "PDF",
    scope: "FULL",
  },
  { id: "delivery-flow", name: "Схема доставки", format: "PNG", scope: "FULL" },
  { id: "ownership", name: "Владельцы таблиц", format: "PDF", scope: "TEAM" },
  { id: "sockets", name: "Маршруты WebSocket", format: "PNG", scope: "FULL" },
] as const;
export const sourceName = (s: Source) =>
  documents.find((d) => d.id === s.document)?.name ?? s.document;

export function errorText(error: unknown) {
  if (error instanceof ApiError) return error.message;
  return "Не удалось выполнить действие. Повторите попытку.";
}

export function Notice({
  children,
  role = "alert",
}: {
  children: ReactNode;
  role?: "alert" | "status";
}) {
  return (
    <div className={"notice " + (role === "alert" ? "alert" : "")} role={role}>
      <AlertCircle size={17} />
      <div>{children}</div>
    </div>
  );
}

export function Spin() {
  return <LoaderCircle aria-hidden size={17} className="spin" />;
}

export function Hash({ label, value }: { label: string; value: string }) {
  const [copied, setCopied] = useState(false);
  const [expand, setExpand] = useState(false);
  useEffect(() => {
    if (copied) {
      const t = window.setTimeout(() => setCopied(false), 1600);
      return () => clearTimeout(t);
    }
  }, [copied]);
  return (
    <span className="hash">
      <span>{label}</span>
      <button
        className="bare"
        title={value}
        aria-label={label + " " + value}
        aria-expanded={expand}
        onClick={() => setExpand(!expand)}
      >
        <code>{expand ? value : value.slice(0, 9)}</code>
      </button>
      <button
        className="bare copy"
        aria-label={copied ? "Скопировано" : "Скопировать " + label}
        title={copied ? "Скопировано" : "Скопировать SHA"}
        onClick={async () => {
          try {
            await navigator.clipboard.writeText(value);
            setCopied(true);
          } catch {
            setExpand(true);
          }
        }}
      >
        {copied ? <Check size={14} /> : <Copy size={14} />}
      </button>
    </span>
  );
}

function useImage(api: Api, id: string) {
  const [image, setImage] = useState<{
    id: string;
    url?: string;
    error?: string;
  }>();
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    let active = true;
    let url: string | undefined;
    setImage(undefined);
    api
      .evidence(id)
      .then((blob) => {
        if (!active) return;
        url = URL.createObjectURL(blob);
        setImage({ id, url });
      })
      .catch((error) => {
        if (active) setImage({ id, error: errorText(error) });
      });
    return () => {
      active = false;
      if (url) URL.revokeObjectURL(url);
    };
  }, [api, id, retry]);
  return {
    image: image?.id === id ? image : undefined,
    reload: () => setRetry((x) => x + 1),
  };
}

export function Dialog({
  title,
  onClose,
  children,
}: {
  title: string;
  onClose: () => void;
  children: ReactNode;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const dialog = ref.current!;
    dialog.showModal();
    return () => dialog.close();
  }, []);
  return (
    <dialog
      ref={ref}
      aria-label={title}
      onCancel={onClose}
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div>
        <div className="dialog-head">
          <h2>{title}</h2>
          <button aria-label="Закрыть" className="icon-btn" onClick={onClose}>
            <X size={20} />
          </button>
        </div>
        {children}
      </div>
    </dialog>
  );
}

export function Crop({
  api,
  source,
  onLoad,
  large = false,
}: {
  api: Api;
  source: Source;
  onLoad?: () => void;
  large?: boolean;
}) {
  const { image, reload } = useImage(api, source.id);
  const [failed, setFailed] = useState(false);
  const [zoom, setZoom] = useState(false);
  const [x, y, x2, y2] = source.bbox.map((n) => Math.round(n * 100));
  return (
    <div className={"proof " + (large ? "proof-large" : "")}>
      <div className="paper">
        {failed || image?.error ? (
          <div className="centered">
            <Notice>{image?.error ?? "Не удалось показать фрагмент."}</Notice>
            <button
              className="button"
              onClick={() => {
                setFailed(false);
                reload();
              }}
            >
              Повторить
            </button>
          </div>
        ) : image?.url ? (
          <button
            className="bare image-btn"
            title="Изменить масштаб"
            aria-label="Изменить масштаб"
            aria-pressed={zoom}
            onClick={() => setZoom(!zoom)}
          >
            <img
              className={zoom ? "zoomed" : ""}
              src={image.url}
              alt={sourceName(source) + ", страница " + source.page}
              onLoad={onLoad}
              onError={() => setFailed(true)}
            />
          </button>
        ) : (
          <div className="loading" role="status">
            <Spin /> Загрузка вырезки
          </div>
        )}
      </div>
      <div className="proof-meta">
        <svg
          viewBox="0 0 106 106"
          aria-label="Положение фрагмента на странице"
          role="img"
        >
          <rect
            x="2"
            y="2"
            width="102"
            height="102"
            rx="4"
            fill="white"
            stroke="#92a5af"
            strokeWidth="3"
          />
          <rect
            x={x + 3}
            y={y + 3}
            width={Math.max(1, x2 - x)}
            height={Math.max(1, y2 - y)}
            fill="#82e6d3"
            stroke="#087364"
            strokeWidth="3"
          />
        </svg>
        <div>
          <strong>{source.document}</strong> · ред. {source.revision} · стр.{" "}
          {source.page}
          <small>
            Область на странице ({x}%, {y}%) – ({x2}%, {y2}%)
          </small>
        </div>
        {image?.url && !failed && (
          <button
            className="icon-btn"
            aria-label={zoom ? "Уменьшить" : "Увеличить"}
            onClick={() => setZoom(!zoom)}
          >
            {zoom ? <ZoomOut size={18} /> : <ZoomIn size={18} />}
          </button>
        )}
      </div>
    </div>
  );
}

export const pause = (ms: number) =>
  new Promise<void>((resolve) => window.setTimeout(resolve, ms));
