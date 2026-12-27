import { readStages, type Stage } from "./events.ts";
export type Scope = "TEAM" | "FULL";

export interface Project {
  project_id: string;
  display_name: string;
}
export interface DocumentSpec {
  id: string;
  name: string;
  format: "PNG" | "PDF";
  scope: Scope;
  role: string;
  file: string;
}
export interface Workspace extends Project {
  base_sha: string | null;
  sources: DocumentSpec[];
  draft?: { version: string; sources: (DocumentSpec & { revision: number })[] };
  project_id: string;
  scope: Scope;
  capabilities: string[];
  access_tag: string;
  revision: string | null;
  active_snapshot_id?: string | null;
}

export interface ReviewRequest {
  project_id: string;
  base_sha: string;
  head_sha: string;
  task: string;
  diff: string;
}

export interface Example {
  title?: string;
  compare?: string;
  id: string;
  request: ReviewRequest;
}

export interface Source {
  id: string;
  document: string;
  revision: number;
  page: number;
  bbox: [number, number, number, number];
}

export interface Finding {
  outcome: "VIOLATION" | "UNCERTAIN";
  file: string;
  line: number;
  reason: string;
  rule?: "CDC-01" | "DB-01" | "WS-01";
  path?: string[];
  sources: Source[];
}

export interface Report {
  review_id: string;
  status: "DONE";
  head_sha: string;
  scope: Scope;
  revision: string;
  verdict: "PASS" | "BLOCK" | "REVIEW";
  capture_cycle?: "PRESENT" | "ABSENT" | "UNKNOWN";
  explanation_mode: "MODEL" | "TEMPLATE";
  findings: Finding[];
}

export interface Ticket {
  review_id: string;
  status: "QUEUED" | "RUNNING" | "FAILED";
}

export type Review = Report | Ticket;
export interface Candidate {
  id: string;
  assertion: string;
  source: Source;
}

export interface Draft {
  import_id: string;
  status: "PENDING" | "FAILED";
  candidates: Candidate[];
}

export interface Snapshot {
  snapshot_id: string;
  status: "BUILDING" | "ACTIVE" | "FAILED" | "RETIRED";
}

const messages: Record<string, string> = {
  INVALID_TOKEN: "Укажите токен или файл доступа ArchGuard.",
  UNAUTHENTICATED: "Срок действия токена истёк или токен недействителен.",
  NOT_FOUND: "Объект не найден или недоступен.",
  REJECTED: "Превышен допустимый размер данных.",
  INVALID_INPUT: "Сервер отклонил данные. Проверьте формат и содержимое.",
  CONFLICT: "Данные этой версии уже зарегистрированы с другим содержимым.",
  STALE: "Версия устарела. Обновите данные и повторите действие.",
  CAPACITY: "Обработчик занят. Повторите попытку чуть позже.",
  UNAVAILABLE: "Сервис пока недоступен. Повторите попытку позже.",
  FAILED:
    "Проверка завершилась с ошибкой. Вердикт не вынесен. Запустите её повторно.",
  NETWORK: "Нет связи с ArchGuard. Проверьте подключение к стенду.",
  TIMEOUT: "Сервер не ответил вовремя. Повторите запрос.",
  INVALID_RESPONSE: "Не удалось подтвердить корректность ответа ArchGuard.",
};

const uuid = (v: unknown): v is string =>
  typeof v === "string" &&
  /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i.test(v);
const sha = (v: unknown) => typeof v === "string" && /^[a-f0-9]{64}$/.test(v);
const text = (v: unknown): v is string => typeof v === "string" && v.length > 0;
const positive = (v: number) => Number.isInteger(v) && v > 0;

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly requestId?: string;

  constructor(status: number, code: string, requestId?: string) {
    const safe = Object.hasOwn(messages, code) ? code : "UNAVAILABLE";
    super(messages[safe]);
    this.name = "ApiError";
    this.status = status;
    this.code = safe;
    if (uuid(requestId)) this.requestId = requestId;
  }
}

export function parseToken(text: string): string {
  const match =
    /^(?:(?:authorization:[ \t]*)?bearer[ \t]+)?([a-f0-9]{64})$/i.exec(
      text.trim(),
    );
  if (!match?.[1]) throw new ApiError(0, "INVALID_TOKEN");
  return match[1].toLowerCase();
}

function check(condition: unknown): asserts condition {
  if (!condition) throw new ApiError(0, "INVALID_RESPONSE");
}

function id(value: string) {
  if (!uuid(value)) throw new ApiError(0, "INVALID_INPUT");
  return value;
}

function source(s: Source): boolean {
  return (
    uuid(s?.id) &&
    text(s.document) &&
    positive(s.page) &&
    positive(s.revision) &&
    Array.isArray(s.bbox) &&
    s.bbox.length === 4 &&
    s.bbox.every((n) => Number.isFinite(n) && n >= 0 && n <= 1) &&
    s.bbox[0] < s.bbox[2] &&
    s.bbox[1] < s.bbox[3]
  );
}

const ruleDocuments = {
  "CDC-01": "adr-cdc",
  "DB-01": "ownership",
  "WS-01": "sockets",
} as const;
export function ruleSource(finding: Finding, docs: DocumentSpec[]) {
  if (!finding.rule || !Object.hasOwn(ruleDocuments, finding.rule)) return;
  const document = ruleDocuments[finding.rule];
  return finding.sources.find((s) =>
    docs.some((d) => d.id === s.document && d.role === document),
  );
}

function review(
  value: Review,
  docs: DocumentSpec[],
  expectedId?: string,
): Review {
  check(
    uuid(value.review_id) && (!expectedId || value.review_id === expectedId),
  );
  if (value.status !== "DONE") {
    check(["QUEUED", "RUNNING", "FAILED"].includes(value.status));
    return value;
  }
  check(
    sha(value.head_sha) &&
      text(value.revision) &&
      ["TEAM", "FULL"].includes(value.scope),
  );
  check(
    ["TEMPLATE", "MODEL"].includes(value.explanation_mode) &&
      Array.isArray(value.findings),
  );
  const team = value.scope === "TEAM";
  if (value.capture_cycle !== undefined)
    check(
      !team && ["PRESENT", "ABSENT", "UNKNOWN"].includes(value.capture_cycle),
    );
  for (const f of value.findings) {
    check(
      text(f?.file) &&
        positive(f.line) &&
        text(f.reason) &&
        Array.isArray(f.sources),
    );
    check(
      f.sources.every(
        (s) =>
          source(s) &&
          docs.some(
            (d) => d.id === s.document && (!team || d.scope === "TEAM"),
          ),
      ),
    );
    if (f.outcome === "VIOLATION") check(ruleSource(f, docs));
    else check(f.outcome === "UNCERTAIN" && f.rule === undefined);
    if (f.path !== undefined)
      check(
        !team &&
          value.capture_cycle === "PRESENT" &&
          Array.isArray(f.path) &&
          f.path.length === 5 &&
          f.path.every(text) &&
          f.path[0] === f.path[4] &&
          f.sources.some((s) =>
            docs.some(
              (d) => d.id === s.document && d.role === "connector-table",
            ),
          ) &&
          f.sources.some((s) =>
            docs.some((d) => d.id === s.document && d.role === "delivery-flow"),
          ),
      );
  }
  const verdict = value.findings.some((f) => f.outcome === "VIOLATION")
    ? "BLOCK"
    : value.findings.length
      ? "REVIEW"
      : "PASS";
  check(
    value.verdict === verdict &&
      (value.capture_cycle === "PRESENT") ===
        value.findings.some((f) => f.path),
  );
  return value;
}

function draft(value: Draft, expectedId?: string) {
  check(
    uuid(value.import_id) && (!expectedId || value.import_id === expectedId),
  );
  check(
    ["PENDING", "FAILED"].includes(value.status) &&
      Array.isArray(value.candidates),
  );
  check(
    value.candidates.every(
      (c) => uuid(c?.id) && text(c.assertion) && source(c.source),
    ),
  );
  return value;
}

function snapshot(value: Snapshot, expectedId?: string) {
  check(
    uuid(value.snapshot_id) &&
      (!expectedId || value.snapshot_id === expectedId),
  );
  check(["BUILDING", "ACTIVE", "FAILED", "RETIRED"].includes(value.status));
  return value;
}

const errors: Record<number, string> = {
  401: "UNAUTHENTICATED",
  404: "NOT_FOUND",
  409: "CONFLICT",
  413: "REJECTED",
  422: "INVALID_INPUT",
  429: "CAPACITY",
  503: "UNAVAILABLE",
};

type ImportOptions = { signal?: AbortSignal; onBusy?: () => void };

// Keep room for the decoder's 105 s timeout within the original 125 s budget.
const decoderDelays = [250, 500, 1000, 2000, 2500, 3000];
function waitForDecoder(ms: number, signal: AbortSignal) {
  signal.throwIfAborted();
  return new Promise<void>((resolve, reject) => {
    const abort = () => {
      clearTimeout(timer);
      reject(signal.reason);
    };
    const timer = setTimeout(
      () => {
        signal.removeEventListener("abort", abort);
        resolve();
      },
      ms * (1 + Math.random() * 0.2),
    );
    signal.addEventListener("abort", abort, { once: true });
  });
}

const validKey = (key: string) =>
  typeof key === "string" && /^[a-z][a-z0-9_-]{0,62}$/.test(key);
function documents(value: DocumentSpec[], scope: Scope) {
  check(
    Array.isArray(value) &&
      value.length <= 5 &&
      value.every(
        (d) =>
          validKey(d?.id) &&
          text(d.name) &&
          text(d.file) &&
          ["PNG", "PDF"].includes(d.format) &&
          ["TEAM", "FULL"].includes(d.scope) &&
          (scope === "FULL" || d.scope === "TEAM") &&
          [
            "ownership",
            "sockets",
            "adr-cdc",
            "connector-table",
            "delivery-flow",
          ].includes(d.role),
      ),
  );
  check(
    new Set(value.map((d) => d.id)).size === value.length &&
      new Set(value.map((d) => d.role)).size === value.length,
  );
}
export class Api {
  #project: string;
  #documents: DocumentSpec[] = [];
  #draft: DocumentSpec[] = [];
  get documents() {
    return this.#documents;
  }
  label(key: string, draft = false) {
    return (
      (draft ? this.#draft : this.#documents).find((s) => s.id === key)?.name ??
      key
    );
  }
  selectRoot(reset: () => void) {
    this.#session.signal.throwIfAborted();
    return new Api(this.#token, reset);
  }
  select(project: string, reset: () => void) {
    check(validKey(project));
    this.#session.signal.throwIfAborted();
    return new Api(this.#token, reset, project);
  }
  async projects(): Promise<Project[]> {
    const { projects } = await this.#request<{ projects: Project[] }>("");
    check(
      Array.isArray(projects) &&
        projects.every(
          (p) => validKey(p?.project_id) && text(p.display_name),
        ) &&
        new Set(projects.map((p) => p.project_id)).size === projects.length,
    );
    return projects;
  }

  #token: string;
  #session = new AbortController();
  #onUnauthorized: () => void;

  constructor(token: string, onUnauthorized: () => void, project = "") {
    if (project) check(validKey(project));
    this.#project = project;
    this.#token = parseToken(token);
    this.#onUnauthorized = onUnauthorized;
  }

  close() {
    this.#token = "";
    this.#session.abort();
  }

  async #request<T>(
    path: string,
    options: {
      body?: object;
      key?: string;
      png?: boolean;
      progress?: (stage: Stage) => void;
    } & ImportOptions = {},
  ): Promise<T> {
    const { body, key, png } = options;
    this.#session.signal.throwIfAborted();
    const signal = AbortSignal.any([
      this.#session.signal,
      ...(options.signal ? [options.signal] : []),
      AbortSignal.timeout(path === "imports" ? 125_000 : 30_000),
    ]);
    const headers = new Headers({
      Authorization: "Bearer " + this.#token,
      Accept: options.progress
        ? "text/event-stream"
        : png
          ? "image/png"
          : "application/json",
    });
    if (key !== undefined) headers.set("Idempotency-Key", key);
    if (body && !(body instanceof FormData))
      headers.set("Content-Type", "application/json");
    try {
      if (path && !this.#project) throw new ApiError(0, "INVALID_INPUT");
      const send = () =>
        fetch("/v2/projects" + (path ? "/" + this.#project + "/" + path : ""), {
          method: body ? "POST" : "GET",
          body:
            body instanceof FormData
              ? body
              : body
                ? JSON.stringify(body)
                : null,
          headers,
          signal,
          mode: "same-origin",
          credentials: "omit",
          redirect: "error",
          cache: "no-store",
          referrerPolicy: "no-referrer",
        });
      let response = await send();
      for (let attempt = 0; !response.ok; attempt++) {
        const error = await response.json().catch(() => null);
        signal.throwIfAborted();
        // The decoder rejects this import before creating a draft. Other
        // failures (including an ambiguous POST timeout) must not be replayed.
        if (
          path === "imports" &&
          response.status === 429 &&
          error?.code === "CAPACITY" &&
          attempt < decoderDelays.length
        ) {
          options.onBusy?.();
          await waitForDecoder(decoderDelays[attempt], signal);
          signal.throwIfAborted();
          response = await send();
          continue;
        }
        const code =
          response.status === 409 && error?.code === "STALE"
            ? "STALE"
            : (errors[response.status] ?? "UNAVAILABLE");
        throw new ApiError(response.status, code, error?.request_id);
      }
      signal.throwIfAborted();
      const media = response.headers.get("content-type")?.split(";")[0];
      if (options.progress) {
        check(response.status === 200 && media === "text/event-stream");
        await readStages(response, options.progress, signal);
        return undefined as T;
      }
      if (png) {
        check(response.status === 200 && media === "image/png");
        const blob = await response.blob();
        const bytes = new Uint8Array(await blob.slice(0, 8).arrayBuffer());
        signal.throwIfAborted();
        check(
          blob.size <= 10 * 1024 * 1024 &&
            [137, 80, 78, 71, 13, 10, 26, 10].every((v, i) => bytes[i] === v),
        );
        return blob as T;
      }
      check(media === "application/json");
      const data = await response.json();
      signal.throwIfAborted();
      check(data && typeof data === "object" && !Array.isArray(data));
      // Only a completed replay of POST /reviews returns 200 instead of 202.
      const accepted = body && !(key && data.status === "DONE");
      check(response.status === (accepted ? 202 : 200));
      return data;
    } catch (error) {
      // Ignore even a late 401 belonging to an already closed session.
      this.#session.signal.throwIfAborted();
      options.signal?.throwIfAborted();
      if (signal.aborted) throw new ApiError(0, "TIMEOUT");
      if (error instanceof ApiError) {
        if (error.status === 401) {
          this.close();
          this.#onUnauthorized();
        }
        throw error;
      }
      throw new ApiError(
        0,
        error instanceof SyntaxError ? "INVALID_RESPONSE" : "NETWORK",
      );
    }
  }

  async workspace(): Promise<Workspace> {
    const ws = await this.#request<Workspace>("workspace");
    check(
      ws.project_id === this.#project &&
        text(ws.display_name) &&
        (ws.revision === null ? ws.base_sha === null : sha(ws.base_sha)) &&
        ["TEAM", "FULL"].includes(ws.scope) &&
        sha(ws.access_tag),
    );
    check(
      Array.isArray(ws.capabilities) &&
        new Set(ws.capabilities).size === ws.capabilities.length &&
        ws.capabilities.includes("review") &&
        ws.capabilities.every(
          (action) =>
            action === "review" ||
            (ws.scope === "FULL" && ["import", "publish"].includes(action)),
        ) &&
        (ws.revision === null || text(ws.revision)),
    );
    documents(ws.sources, ws.scope);
    if (ws.capabilities.includes("publish")) {
      check(
        (ws.active_snapshot_id === null || uuid(ws.active_snapshot_id)) &&
          ws.draft &&
          sha(ws.draft.version),
      );
      documents(ws.draft.sources, "FULL");
      check(
        ws.draft.sources.length > 0 &&
          ws.draft.sources.every((d) => positive(d.revision)),
      );
    } else check(ws.active_snapshot_id === undefined && ws.draft === undefined);
    this.#documents = ws.sources;
    this.#draft = ws.draft?.sources ?? [];
    return ws;
  }

  async examples(): Promise<Example[]> {
    const { examples } = await this.#request<{ examples: Example[] }>(
      "examples",
    );
    check(
      Array.isArray(examples) &&
        examples.length <= 100 &&
        examples.every(
          (e) =>
            text(e?.id) &&
            /^[A-Za-z0-9_-]{1,40}$/.test(e.id) &&
            e.id !== "local" &&
            (!e.title || text(e.title)) &&
            (!e.compare || examples.some((x) => x.id === e.compare)) &&
            e.request?.project_id === this.#project &&
            sha(e.request.base_sha) &&
            sha(e.request.head_sha) &&
            text(e.request.task) &&
            text(e.request.diff),
        ) &&
        new Set(examples.map((e) => e.id)).size === examples.length,
    );
    return examples;
  }

  async submit(body: ReviewRequest, key: string): Promise<Review> {
    if (!/^[!-~]{8,128}$/.test(key)) throw new ApiError(0, "INVALID_INPUT");
    if (body.project_id !== this.#project)
      throw new ApiError(422, "INVALID_INPUT");
    return review(
      await this.#request<Review>("reviews", { body, key }),
      this.#documents,
    );
  }

  async watch(reviewId: string, progress: (stage: Stage) => void) {
    try {
      await this.#request<void>("reviews/" + id(reviewId) + "/events", {
        progress,
      });
    } catch (error) {
      this.#session.signal.throwIfAborted();
      if (
        !(error instanceof ApiError) ||
        [401, 403, 409].includes(error.status)
      )
        throw error;
      // A gateway without SSE, a closed stream and a timeout all lead to
      // the same authenticated GET. Never resubmit the change.
    }
  }

  async review(reviewId: string): Promise<Review> {
    return review(
      await this.#request<Review>("reviews/" + id(reviewId)),
      this.#documents,
      reviewId,
    );
  }

  async evidence(evidenceId: string): Promise<Blob> {
    return this.#request<Blob>("evidence/" + id(evidenceId), { png: true });
  }

  async upload(
    file: File,
    key: string,
    scope: Scope,
    revision: number,
    options?: ImportOptions,
  ): Promise<Draft> {
    if (file.size > 10 * 1024 * 1024) throw new ApiError(413, "REJECTED");
    const body = new FormData();
    body.set("project_id", this.#project);
    body.set("file", file);
    body.set("doc_key", key);
    body.set("scope_id", scope);
    body.set("revision", String(revision));
    const value = draft(
      await this.#request<Draft>("imports", { ...options, body }),
    );
    check(
      value.candidates.every(
        (c) => c.source.document === key && c.source.revision === revision,
      ),
    );
    return value;
  }

  async registered(
    key: string,
    revision: number,
    version: string,
    options?: ImportOptions,
  ): Promise<Draft> {
    const value = draft(
      await this.#request<Draft>("imports", {
        ...options,
        body: { project_id: this.#project, doc_key: key, version, revision },
      }),
    );
    check(
      value.candidates.every(
        (c) => c.source.document === key && c.source.revision === revision,
      ),
    );
    return value;
  }

  async draft(importId: string): Promise<Draft> {
    return draft(
      await this.#request<Draft>("imports/" + id(importId)),
      importId,
    );
  }

  async publish(
    previous: string | null,
    imports: string[],
    approved: string[],
    ruleset: string,
  ): Promise<Snapshot> {
    const body = {
      project_id: this.#project,
      ruleset,
      previous_id: previous,
      imports,
      approved,
    };
    return snapshot(await this.#request<Snapshot>("snapshots", { body }));
  }

  async snapshot(snapshotId: string): Promise<Snapshot> {
    return snapshot(
      await this.#request<Snapshot>("snapshots/" + id(snapshotId)),
      snapshotId,
    );
  }
}
