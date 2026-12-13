export type Scope = "TEAM" | "FULL";

export interface Workspace {
  project_id: "quiz";
  scope: Scope;
  capabilities: string[];
  access_tag: string;
  revision: string | null;
  active_snapshot_id?: string | null;
}

export interface ReviewRequest {
  project_id: "quiz";
  base_sha: string;
  head_sha: string;
  task: string;
  diff: string;
}

export interface Example {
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
export function ruleSource(finding: Finding) {
  if (!finding.rule || !Object.hasOwn(ruleDocuments, finding.rule)) return;
  const document = ruleDocuments[finding.rule];
  return finding.sources.find((s) => s.document === document);
}

function review(value: Review, expectedId?: string): Review {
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
          source(s) && (!team || ["adr-cdc", "ownership"].includes(s.document)),
      ),
    );
    if (f.outcome === "VIOLATION")
      check(ruleSource(f) && (!team || f.rule !== "WS-01"));
    else check(f.outcome === "UNCERTAIN" && f.rule === undefined);
    if (f.path !== undefined)
      check(
        !team &&
          value.capture_cycle === "PRESENT" &&
          Array.isArray(f.path) &&
          f.path.length === 5 &&
          f.path.every(text) &&
          f.path[0] === f.path[4] &&
          f.sources.some((s) => s.document === "connector-table") &&
          f.sources.some((s) => s.document === "delivery-flow"),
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

export class Api {
  #token: string;
  #session = new AbortController();
  #onUnauthorized: () => void;

  constructor(token: string, onUnauthorized: () => void) {
    this.#token = parseToken(token);
    this.#onUnauthorized = onUnauthorized;
  }

  close() {
    this.#token = "";
    this.#session.abort();
  }

  async #request<T>(
    path: string,
    options: { body?: object; key?: string; png?: boolean } = {},
  ): Promise<T> {
    const { body, key, png } = options;
    this.#session.signal.throwIfAborted();
    const signal = AbortSignal.any([
      this.#session.signal,
      AbortSignal.timeout(body instanceof FormData ? 125_000 : 30_000),
    ]);
    const headers = new Headers({
      Authorization: "Bearer " + this.#token,
      Accept: png ? "image/png" : "application/json",
    });
    if (key !== undefined) headers.set("Idempotency-Key", key);
    if (body && !(body instanceof FormData))
      headers.set("Content-Type", "application/json");
    try {
      const response = await fetch("/v1/" + path, {
        method: body ? "POST" : "GET",
        body:
          body instanceof FormData ? body : body ? JSON.stringify(body) : null,
        headers,
        signal,
        mode: "same-origin",
        credentials: "omit",
        redirect: "error",
        cache: "no-store",
        referrerPolicy: "no-referrer",
      });
      signal.throwIfAborted();
      if (!response.ok) {
        const error = await response.json().catch(() => null);
        const code =
          response.status === 409 && error?.code === "STALE"
            ? "STALE"
            : (errors[response.status] ?? "UNAVAILABLE");
        throw new ApiError(response.status, code, error?.request_id);
      }
      const media = response.headers.get("content-type")?.split(";")[0];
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
      ws.project_id === "quiz" &&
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
    if (ws.capabilities.includes("publish"))
      check(ws.active_snapshot_id === null || uuid(ws.active_snapshot_id));
    else check(ws.active_snapshot_id === undefined);
    return ws;
  }

  async examples(): Promise<Example[]> {
    const { examples } = await this.#request<{ examples: Example[] }>(
      "examples",
    );
    check(
      Array.isArray(examples) &&
        examples.length > 0 &&
        examples.every(
          (e) =>
            text(e?.id) &&
            /^(P0[1-9]|P1[0-2]|U0[1-3])$/.test(e.id) &&
            e.request?.project_id === "quiz" &&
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
    return review(await this.#request<Review>("reviews", { body, key }));
  }

  async review(reviewId: string): Promise<Review> {
    return review(
      await this.#request<Review>("reviews/" + id(reviewId)),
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
  ): Promise<Draft> {
    if (file.size > 10 * 1024 * 1024) throw new ApiError(413, "REJECTED");
    const body = new FormData();
    body.set("project_id", "quiz");
    body.set("file", file);
    body.set("doc_key", key);
    body.set("scope_id", scope);
    body.set("revision", String(revision));
    const value = draft(await this.#request<Draft>("imports", { body }));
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
  ): Promise<Snapshot> {
    const body = {
      project_id: "quiz",
      ruleset: "quiz-v1",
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
