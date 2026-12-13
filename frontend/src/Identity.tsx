import { useRef, useState } from "react";
import {
  ArrowRight,
  FileKey2,
  KeyRound,
  LockKeyhole,
  ShieldCheck,
} from "lucide-react";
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

function Diagram() {
  return (
    <svg
      className="blueprint"
      viewBox="0 0 600 340"
      fill="none"
      aria-hidden="true"
    >
      <defs>
        <pattern id="grid" patternUnits="userSpaceOnUse" width="72" height="36">
          <path
            d="M0 0 72 36 M0 36 72 0"
            stroke="#7595b8"
            strokeOpacity=".25"
          />
          <circle cx="36" cy="18" r="1.4" fill="#8ea8c4" opacity=".5" />
        </pattern>
        <linearGradient id="glass" x1="0" x2="1" y1="0" y2="1">
          <stop stopColor="#236d7d" />
          <stop offset="1" stopColor="#11283f" />
        </linearGradient>
        <linearGradient id="metal" x1="0" x2="1" y1="0" y2="1">
          <stop stopColor="#335672" />
          <stop offset="1" stopColor="#15304b" />
        </linearGradient>
        <linearGradient id="lit" x1="0" x2="1" y1="0" y2="1">
          <stop stopColor="#a1ffdd" />
          <stop offset="1" stopColor="#28ccbb" />
        </linearGradient>
        <radialGradient id="fade">
          <stop offset=".45" stopColor="white" />
          <stop offset="1" />
        </radialGradient>
        <mask id="field">
          <rect width="600" height="340" fill="url(#fade)" />
        </mask>
      </defs>
      <rect width="600" height="340" fill="url(#grid)" mask="url(#field)" />
      <g strokeWidth="1.5" strokeLinejoin="round">
        <path
          d="m28 118 130 65 144-72 162 81 110-55M55 242l195-98 163 82 110-55"
          stroke="#6995b2"
          strokeDasharray="4 6"
        />
        <path
          d="M67 182 276 287 544 153M288 27 72 135M219 319l301-151"
          stroke="#486a88"
        />
        <path
          d="m130 144 166 83 152-76M130 144l144-72 174 79M296 227l-80 40v37"
          stroke="#5ce8ca"
        />
        {[
          [130, 144, 36],
          [448, 151, 46],
          [296, 227, 35],
          [274, 72, 16],
        ].map(([x, y, h], i) => (
          <g transform={"translate(" + x + "," + y + ")"} key={i}>
            <path d="M-50 0 0 25 50 0 0-25Z" fill="#0c243b" stroke="#55869b" />
            <path
              d={"M-38 0 0 19 38 0v-" + h + "l-76 0Z"}
              fill="#152e48"
              stroke="#6892b0"
            />
            <path
              d={"M-38 0 0 19v-" + h + "l-38-19Z"}
              fill="#26435c"
              stroke="#6892b0"
            />
            <path
              d="M-38 0 0-19 38 0 0 19Z"
              fill="url(#metal)"
              stroke="#92aec4"
              transform={"translate(0,-" + h + ")"}
            />
            <path
              d="m-11 0 11-5.5L11 0 0 5.5Z"
              fill="#97bbd3"
              transform={"translate(0,-" + h + ")"}
            />
            <path d="M-31-7l10 5" stroke="#5ce8ca" />
          </g>
        ))}
        <g transform="translate(288,133)">
          <path
            d="M-100 0 0 50 100 0v18L0 68l-100-50Z"
            fill="#0c283d"
            stroke="#6b9db9"
          />
          <path
            d="M-100 0 0-50 100 0 0 50Z"
            fill="url(#glass)"
            stroke="#77e9db"
          />
          <path
            d="M-80 0 0-40 80 0 0 40Z"
            stroke="#6fd9cb"
            strokeDasharray="3 4"
          />
          <path
            d="m-72-60 72 36 72-36v60L0 36-72 0Z"
            fill="#28dab1"
            fillOpacity=".08"
            stroke="#76ead6"
            strokeDasharray="3 5"
          />
          <path
            d="M-72-31 0-67 72-31 0 5Z"
            fill="#164355"
            fillOpacity=".85"
            stroke="#53d3c3"
          />
          <path
            d="M-72-70 0-34 72-70v12L0-22l-72-36Z"
            fill="#148582"
            stroke="#92ffe8"
          />
          <path
            d="M-72-70 0-106 72-70 0-34Z"
            fill="url(#lit)"
            stroke="#acffeb"
          />
          <path d="m-27-67 20 10 34-23" stroke="#12394b" strokeWidth="6" />
          <path d="M0 50v18m-86-52 17 9" stroke="#83cdca" />
        </g>
        {[
          [216, 304],
          [67, 182],
          [544, 153],
          [211, 184],
          [372, 189],
          [204, 107],
        ].map(([x, y]) => (
          <circle
            key={x}
            cx={x}
            cy={y}
            r={3.5}
            fill="#83ffe3"
            stroke="#1c5965"
          />
        ))}
      </g>
    </svg>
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
    <main className="login">
      <section className="intro">
        <Logo />
        <div className="intro-art">
          <Diagram />
          <h1>
            Архитектурный контроль
            <br />
            изменений
          </h1>
          <p>
            Проверяйте патчи по правилам проекта и прослеживайте связи до
            исходных документов.
          </p>
        </div>
        <div className="intro-foot">
          <LockKeyhole size={15} /> Закрытый контур
        </div>
      </section>
      <section className="signin">
        <div className="signin-box">
          <div className="key-icon">
            <KeyRound size={25} />
          </div>
          <h2>Вход в ArchGuard</h2>
          <p>
            Используйте файл доступа или токен, который выдал администратор
            проекта.
          </p>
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
            <span>или перетащить файл .header сюда</span>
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
              placeholder="Вставьте токен"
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
                  Войти <ArrowRight size={18} />
                </>
              )}
            </button>
          </form>
          <div className="hint">
            <ShieldCheck size={17} />
            При выходе или перезагрузке страницы токен удаляется из памяти
            вкладки.
          </div>
        </div>
      </section>
    </main>
  );
}
