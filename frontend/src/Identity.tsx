import { type ReactNode, useRef, useState } from "react";
import { ArrowRight, FileKey2, LockKeyhole } from "lucide-react";
import { Notice, Spin } from "./common";
import { Gateway } from "./Gateway";

export function Logo() {
  return (
    <span className="brand">
      <svg viewBox="0 0 36 36" fill="none" aria-hidden="true">
        <path
          d="M2 32V18a16 16 0 0 1 32 0v14h-8V18a8 8 0 0 0-16 0v14z"
          fill="currentColor"
        />
        <path d="m18 19 6 6-6 6-6-6z" fill="#ffbf6a" />
      </svg>
      ArchGuard
    </span>
  );
}

export function AccessFrame({ children }: { children: ReactNode }) {
  return (
    <main className="access">
      <div className="blueprint">
        <Logo />
        <Gateway />
        <p>
          Архитектурный контроль
          <br />
          изменений в коде
        </p>
      </div>
      <div className="access-body">{children}</div>
    </main>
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
    <AccessFrame>
      <div className="signin-box">
        <h1>Вход в ArchGuard</h1>
        <p>Используйте файл или токен, который выдал администратор проекта.</p>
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
            const files = e.dataTransfer.files;
            if (files.length === 1) void login(files[0]);
            else setError("Выберите один файл доступа.");
          }}
        >
          <FileKey2 size={25} strokeWidth={1.7} />
          <span>
            <b>Выбрать файл доступа</b>
            <small>или перетащить сюда файл .header</small>
          </span>
        </button>
        <div className="separator">или</div>
        <form
          autoComplete="off"
          onSubmit={(e) => {
            e.preventDefault();
            if (input.current) void login(input.current.value);
          }}
        >
          <label htmlFor="token" className="token-label">
            Токен доступа
          </label>
          <input
            type="password"
            ref={input}
            id="token"
            autoComplete="off"
            placeholder="Вставьте токен"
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
              <>
                Войти по токену <ArrowRight size={17} />
              </>
            )}
          </button>
        </form>
        <div className="hint">
          <LockKeyhole size={15} />
          <span>
            Токен хранится в памяти вкладки. После обновления страницы войдите
            снова.
          </span>
        </div>
      </div>
    </AccessFrame>
  );
}
