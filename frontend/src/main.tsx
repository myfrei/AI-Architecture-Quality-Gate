import { useCallback, useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { flushSync } from "react-dom";
import {
  BookOpen,
  Check,
  ChevronDown,
  ChevronRight,
  FolderGit2,
  RefreshCw,
  Search,
  GitPullRequest,
  Info,
  LogOut,
  PanelTop,
  ShieldCheck,
} from "lucide-react";
import { Api, ApiError, parseToken, type Project, type Workspace } from "./api";
import { curator, errorText, type Session, Dialog } from "./common";
import { AccessFrame, Login, Logo } from "./Identity";
import { ReviewDesk } from "./ReviewDesk";
import { SourceDesk } from "./SourceDesk";
import "@fontsource/ibm-plex-mono/latin-500.css";
import "@fontsource/ibm-plex-mono/cyrillic-500.css";
import "./style.css";

type Active = { api: Api; ws: Workspace };
function App() {
  const [active, setActive] = useState<Active>();
  const [projects, setProjects] = useState<Project[]>();
  const [switching, setSwitching] = useState(false);
  const [message, setMessage] = useState("");
  const [generation, setGeneration] = useState(0);
  const current = useRef<Api | null>(null);
  const logout = useCallback((reason = "") => {
    current.current?.close();
    current.current = null;
    history.replaceState(null, "", location.pathname);
    setMessage(reason);
    setProjects(undefined);
    setSwitching(false);
    setActive(undefined);
    setGeneration((v) => v + 1);
  }, []);
  useEffect(() => {
    // Remove credentials and all protected content before a browser history snapshot.
    const clear = () => flushSync(() => logout());
    window.addEventListener("pagehide", clear);
    return () => window.removeEventListener("pagehide", clear);
  }, [logout]);
  function expired(api: Api) {
    if (current.current === api)
      logout(
        "Токен недействителен или срок его действия истёк. Войдите снова.",
      );
  }
  async function open(id: string) {
    const previous = current.current;
    if (!previous) return;
    const api = previous.select(id, () => expired(api));
    current.current = api;
    previous.close();
    history.replaceState(null, "", location.pathname);
    setActive(undefined);
    setSwitching(true);
    try {
      const ws = await api.workspace();
      if (current.current !== api) return;
      history.replaceState(
        null,
        "",
        curator(ws) && !ws.revision ? "#sources" : "#review",
      );
      setActive({ api, ws });
      setSwitching(false);
    } catch (error) {
      if (current.current === api) logout(errorText(error));
    }
  }
  async function list(api: Api, auto: boolean) {
    const rows = await api.projects();
    if (current.current !== api) return;
    setProjects(rows);
    if (auto && rows.length === 1) await open(rows[0].project_id);
  }
  async function login(value: string) {
    const token = parseToken(value);
    if (current.current) return;
    const api = new Api(token, () => expired(api));
    current.current = api;
    try {
      await list(api, true);
    } catch (error) {
      if (current.current === api) current.current = null;
      api.close();
      throw new Error(errorText(error));
    }
  }
  async function reselect() {
    const old = current.current;
    if (!old) return;
    const api = old.selectRoot(() => expired(api));
    current.current = api;
    old.close();
    history.replaceState(null, "", location.pathname);
    setActive(undefined);
    setProjects([]);
    setSwitching(true);
    try {
      await list(api, false);
      if (current.current === api) setSwitching(false);
    } catch (error) {
      if (current.current === api) logout(errorText(error));
    }
  }
  if (active)
    return (
      <Workbench
        key={active.ws.access_tag}
        active={active}
        logout={logout}
        reselect={reselect}
      />
    );
  if (!projects)
    return <Login key={generation} initialError={message} onLogin={login} />;
  return (
    <AccessFrame>
      <ProjectPicker
        projects={projects}
        busy={switching}
        open={open}
        refresh={reselect}
        logout={logout}
      />
    </AccessFrame>
  );
}

function ProjectPicker({
  projects,
  busy,
  open,
  refresh,
  logout,
}: {
  projects: Project[];
  busy: boolean;
  open: (id: string) => void;
  refresh: () => void;
  logout: () => void;
}) {
  const [query, setQuery] = useState("");
  const matches = projects.filter((p) =>
    [p.display_name, p.project_id].some((value) =>
      value.toLowerCase().includes(query.trim().toLowerCase()),
    ),
  );
  return (
    <div className="projects">
      <div className="picker-head">
        <h1>
          {busy
            ? "Открываем проект"
            : projects.length
              ? "Выберите проект"
              : "Нет доступных проектов"}
        </h1>
        <button
          className="icon-btn"
          disabled={busy}
          onClick={() => {
            setQuery("");
            refresh();
          }}
          aria-label="Обновить"
          title="Обновить список"
        >
          <RefreshCw size={18} />
        </button>
      </div>
      {busy ? (
        <p role="status">Загружаем рабочую область…</p>
      ) : !projects.length ? (
        <p>
          Попросите администратора назначить вам роль в проекте и обновите
          список.
        </p>
      ) : (
        <>
          {projects.length > 4 && (
            <label className="project-search">
              <Search size={16} />
              <input
                type="search"
                aria-label="Поиск проектов"
                placeholder="Название или идентификатор"
                value={query}
                onChange={(e) => setQuery(e.currentTarget.value)}
              />
            </label>
          )}
          <div className="project-list">
            {matches.map((p) => (
              <button
                className="project-choice"
                key={p.project_id}
                onClick={() => open(p.project_id)}
              >
                <FolderGit2 size={22} strokeWidth={1.65} />
                <span>
                  <strong>{p.display_name}</strong>
                  <code>{p.project_id}</code>
                </span>
                <ChevronRight size={18} />
              </button>
            ))}
            {!matches.length && <p>Проектов с таким названием нет.</p>}
          </div>
        </>
      )}
      <button className="bare picker-exit" onClick={() => logout()}>
        <LogOut size={16} />
        Выйти
      </button>
    </div>
  );
}

function Workbench({
  active,
  reselect,
  logout,
}: {
  active: Active;
  reselect: () => void;
  logout: (reason?: string) => void;
}) {
  const { api } = active;
  const [ws, setWs] = useState(active.ws);
  const [info, setInfo] = useState(false);
  const canEdit = curator(ws);
  const page = () =>
    location.hash === "#sources" && canEdit ? "sources" : "review";
  const [panel, setPanel] = useState(page);
  const pending = useRef<Promise<Workspace> | null>(null);
  const mounted = useRef(true);
  const refresh = useCallback(async () => {
    // A check started before a publication cannot confirm the new snapshot.
    if (pending.current) await pending.current;
    if (!mounted.current)
      return Promise.reject(new DOMException("", "AbortError"));
    if (!pending.current) {
      pending.current = api
        .workspace()
        .then((fresh) => {
          if (
            fresh.access_tag !== active.ws.access_tag ||
            fresh.scope !== active.ws.scope
          )
            throw new ApiError(404, "NOT_FOUND");
          if (mounted.current) setWs(fresh);
          return fresh;
        })
        .catch((e) => {
          if (mounted.current)
            logout(
              e instanceof ApiError && e.status === 404
                ? "Права доступа изменились. Войдите снова."
                : "Не удалось подтвердить доступ. Войдите снова.",
            );
          throw e;
        })
        .finally(() => {
          pending.current = null;
        });
    }
    return pending.current;
  }, [active, api, logout]);
  useEffect(() => {
    mounted.current = true;
    const sync = () => {
      if (!document.hidden && !pending.current) void refresh().catch(() => {});
    };
    const timer = window.setInterval(sync, 12000);
    const change = () => {
      setInfo(false);
      setPanel(page());
      sync();
      window.scrollTo(0, 0);
    };
    window.addEventListener("hashchange", change);
    window.addEventListener("focus", sync);
    document.addEventListener("visibilitychange", sync);
    return () => {
      mounted.current = false;
      window.clearInterval(timer);
      window.removeEventListener("hashchange", change);
      window.removeEventListener("focus", sync);
      document.removeEventListener("visibilitychange", sync);
    };
  }, [refresh, canEdit]);
  const session: Session = { api, ws, refresh };
  const role = ws.scope === "FULL" ? "Архитектор" : "Разработчик";
  return (
    <>
      <header className="top">
        <div className="top-inner">
          <Logo />
          <div className="project-line">
            <button
              className="bare switch-project"
              aria-label={"Сменить проект · " + ws.display_name}
              title={"Сменить проект · " + ws.display_name}
              onClick={reselect}
            >
              <PanelTop size={16} />
              <strong>{ws.display_name}</strong>
              <ChevronDown size={15} />
            </button>
          </div>
          <nav aria-label="Рабочая область">
            <a
              href="#review"
              aria-current={panel === "review" ? "page" : undefined}
            >
              <GitPullRequest size={17} />
              Проверка
            </a>
            {canEdit && (
              <a
                href="#sources"
                aria-current={panel === "sources" ? "page" : undefined}
              >
                <BookOpen size={17} />
                Источники
              </a>
            )}
          </nav>
          <div className="account">
            <button
              className="bare version"
              aria-label={
                ws.revision ? "База опубликована" : "Нет активной базы"
              }
              onClick={() => setInfo(true)}
              title={
                ws.revision
                  ? "Информация о публикации"
                  : "Дождитесь публикации базы"
              }
            >
              <i className={ws.revision ? "online" : "offline"} />
              <span>
                {ws.revision ? "База опубликована" : "Нет активной базы"}
              </span>
              <Info size={14} />
            </button>
            <button
              className="identity"
              aria-label={"Сведения о доступе · " + role + " " + ws.scope}
              onClick={() => setInfo(true)}
            >
              <ShieldCheck size={19} />
              <span className="role">
                {role} <small>{ws.scope}</small>
              </span>
              <ChevronDown size={15} />
            </button>
            <button
              className="signout"
              aria-label="Выйти"
              title="Выйти и очистить рабочую область"
              onClick={() => logout()}
            >
              <LogOut size={18} />
            </button>
          </div>
        </div>
      </header>
      <main className="workspace">
        <div hidden={panel !== "review"}>
          <ReviewDesk
            key={ws.base_sha}
            session={session}
            visible={panel === "review"}
          />
        </div>
        {canEdit && (
          <div hidden={panel !== "sources"}>
            <SourceDesk
              key={ws.draft?.version}
              session={session}
              visible={panel === "sources"}
            />
          </div>
        )}
      </main>
      {info && (
        <Dialog title="Рабочая область" onClose={() => setInfo(false)}>
          <div className="info-box">
            <h3>
              <ShieldCheck size={19} /> {role} · {ws.scope}
            </h3>
            <p>
              Проект {ws.display_name} ·{" "}
              {ws.revision ? "активная редакция" : "ожидается публикация"}
            </p>
            {ws.revision && <code>{ws.revision}</code>}
            <p>
              <Check size={16} /> Проверка изменений и просмотр своих отчётов
            </p>
            {canEdit && (
              <p>
                <Check size={16} /> Загрузка документов и публикация фактов
              </p>
            )}
            <button className="button" onClick={() => logout()}>
              <LogOut size={16} /> Сменить пользователя
            </button>
          </div>
        </Dialog>
      )}
    </>
  );
}

createRoot(document.getElementById("root")!).render(<App />);
