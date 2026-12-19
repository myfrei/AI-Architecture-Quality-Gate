import { useRef, useState } from "react";
import { FileKey2, ShieldCheck } from "lucide-react";
import { Notice, Spin } from "./common";

export function Logo() {
  return (
    <span className="brand">
      <svg viewBox="0 0 36 38" fill="none" aria-hidden="true">
        <path d="M18 1 34 10v17l-16 10L2 27V10Z" fill="#61ead0" />
        <path d="M9 26 16 10h4l7 16h-5l-4-10-4 10z" fill="#0c2532" />
        <path d="m18 28-3-3 3-3 3 3Z" fill="#0c2532" />
      </svg>
      ArchGuard
    </span>
  );
}

export function Login({
  onLogin,
  initialError,
}: {
  onLogin: (value: string) => Promise<void>;
  initialError: string;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(initialError);
  const [drag, setDrag] = useState(false);
  const file = useRef<HTMLInputElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const login = async (value: File | string) => {
    if (busy) return;
    setBusy(true);
    setError("");
    if (input.current) input.current.value = "";
    try {
      if (typeof value !== "string" && value.size > 512)
        throw new Error("Выберите файл доступа с расширением .header.");
      const token = typeof value === "string" ? value : await value.text();
      await onLogin(token);
    } catch (error) {
      setError(
        error instanceof Error
          ? error.message
          : "Не удалось войти. Проверьте ключ доступа.",
      );
      setBusy(false);
    }
  };
  return (
    <div className="login">
      <header className="top">
        <div className="top-inner">
          <Logo />
        </div>
      </header>
      <main className="signin">
        <div className="signin-box">
          <h1>Вход</h1>
          <p>Файл доступа или токен выдаёт администратор проекта.</p>
          <input
            hidden
            ref={file}
            type="file"
            aria-label="Файл доступа"
            accept=".header,.txt"
            disabled={busy}
            onChange={(e) => {
              const value = e.target.files?.[0];
              e.target.value = "";
              if (value) void login(value);
            }}
          />
          <button
            type="button"
            className={"drop-token " + (drag ? "drag" : "")}
            disabled={busy}
            onClick={() => file.current?.click()}
            onDragOver={(e) => {
              e.preventDefault();
              setDrag(true);
            }}
            onDragLeave={() => setDrag(false)}
            onDrop={(e) => {
              e.preventDefault();
              setDrag(false);
              const value = e.dataTransfer.files[0];
              if (value) void login(value);
            }}
          >
            <FileKey2 size={26} />
            <b>Выбрать файл доступа</b>
            <span>Перетащите сюда файл .header</span>
          </button>
          <div className="separator">или</div>
          <form
            autoComplete="off"
            onSubmit={(e) => {
              e.preventDefault();
              if (input.current) void login(input.current.value);
            }}
          >
            <label htmlFor="token">Токен доступа</label>
            <input
              type="password"
              ref={input}
              id="token"
              autoComplete="off"
              spellCheck={false}
              required
              maxLength={512}
              disabled={busy}
            />
            {error && <Notice>{error}</Notice>}
            <button type="submit" className="primary button" disabled={busy}>
              {busy ? (
                <>
                  <Spin /> Проверяем доступ
                </>
              ) : (
                <>Войти по токену</>
              )}
            </button>
          </form>
          <div className="hint">
            <ShieldCheck size={17} />
            После выхода или обновления страницы потребуется войти снова.
          </div>
        </div>
      </main>
    </div>
  );
}
