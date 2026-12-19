import assert from "node:assert/strict";
import test, { type TestContext } from "node:test";

import { Api, ApiError, parseToken, type ReviewRequest } from "../src/api.ts";

const token = "b".repeat(64);
const id = "11b10688-b0d8-4fcb-89d4-9154228a633c";
const other = "33e051b4-b78e-48e2-9330-a1b691d8d737";
const subscriptions = {
  id: "connector-table",
  name: "Подписчики",
  role: "connector-table",
  scope: "FULL",
  format: "PDF",
  file: "sub.pdf",
};
const writes = {
  ...subscriptions,
  id: "delivery-flow",
  role: "delivery-flow",
  format: "PNG",
  file: "map.png",
};
const workspace = {
  display_name: "Quiz",
  base_sha: "a".repeat(64),
  sources: [],
  project_id: "quiz",
  scope: "TEAM",
  capabilities: ["review"],
  access_tag: "d".repeat(64),
  revision: "team-1",
};
const request: ReviewRequest = {
  project_id: "quiz",
  base_sha: "a".repeat(64),
  head_sha: "c".repeat(64),
  task: "Проверка",
  diff: "patch",
};
const ticket = { review_id: id, status: "QUEUED" };
const pass = {
  review_id: id,
  status: "DONE",
  head_sha: request.head_sha,
  scope: "TEAM",
  revision: "team-1",
  verdict: "PASS",
  findings: [],
  explanation_mode: "TEMPLATE",
};
const source = {
  id,
  document: "ownership",
  page: 1,
  revision: 2,
  bbox: [0, 0, 1, 1],
};
const draft = {
  import_id: id,
  status: "PENDING",
  candidates: [{ id: other, assertion: "Факт", source }],
};

function mock(t: TestContext, ...responses: Response[]) {
  return t.mock.method(globalThis, "fetch", async () => {
    const response = responses.shift();
    assert.ok(response);
    return response;
  });
}
const client = () =>
  new Api(token, () => assert.fail("Unexpected session reset"), "quiz");

test("parse a token or a single Authorization header, never echo a rejected value", () => {
  for (const raw of [
    token,
    "Bearer " + token,
    "Authorization: Bearer " + token + "\r\n",
  ])
    assert.equal(parseToken(raw), token);
  for (const raw of [
    "",
    token + "\r\nOther: x",
    token.slice(1),
    "Cookie: " + token,
  ]) {
    assert.throws(
      () => parseToken(raw),
      (error) =>
        error instanceof ApiError &&
        error.code === "INVALID_TOKEN" &&
        !error.message.includes(token),
    );
  }
  assert.equal(JSON.stringify(client()), "{}");
});

test("use same-origin private requests without cookies, caching or redirects", async (t) => {
  const examples = [{ id: "P01", request }];
  const fetch = mock(
    t,
    Response.json(workspace),
    Response.json({ examples }),
    Response.json(ticket, { status: 202 }),
    Response.json(pass),
  );
  const api = client();
  assert.deepEqual(await api.workspace(), workspace);
  assert.deepEqual(await api.examples(), examples);
  assert.deepEqual(await api.submit(request, "first-key"), ticket);
  assert.deepEqual(await api.submit(request, "first-key"), pass);
  const calls = fetch.mock.calls.map((c) => c.arguments);
  assert.deepEqual(
    calls.map((c) => c[0]),
    [
      "/v2/projects/quiz/workspace",
      "/v2/projects/quiz/examples",
      "/v2/projects/quiz/reviews",
      "/v2/projects/quiz/reviews",
    ],
  );
  for (const [, init] of calls) {
    assert.equal(init?.cache, "no-store");
    assert.equal(init?.mode, "same-origin");
    assert.equal(init?.credentials, "omit");
    assert.equal(init?.redirect, "error");
    assert.equal(
      new Headers(init?.headers).get("Authorization"),
      "Bearer " + token,
    );
  }
  assert.equal(
    new Headers(calls[2]?.[1]?.headers).get("Idempotency-Key"),
    "first-key",
  );
  assert.deepEqual(JSON.parse(String(calls[2]?.[1]?.body)), request);
});

test("reject malformed IDs and keys before network access", async (t) => {
  const fetch = mock(t);
  const api = client();
  await assert.rejects(api.review("../workspace"), ApiError);
  await assert.rejects(api.evidence("//other.invalid"), ApiError);
  await assert.rejects(api.submit(request, "bad\nheader"), ApiError);
  assert.equal(fetch.mock.callCount(), 0);
});

test("only FULL reports may include a closed CDC path and private sources", async (t) => {
  const finding = {
    file: "cdc/export.json",
    line: 12,
    reason: "Проверьте маршрут.",
    outcome: "UNCERTAIN",
    path: ["table", "export", "topic", "consumer", "table"],
    sources: [
      { ...source, document: "connector-table" },
      { ...source, document: "delivery-flow", id: other },
    ],
  };
  const full = {
    ...pass,
    scope: "FULL",
    capture_cycle: "PRESENT",
    verdict: "REVIEW",
    findings: [finding],
  };
  mock(
    t,
    Response.json({
      ...workspace,
      scope: "FULL",
      sources: [subscriptions, writes],
    }),
    Response.json(full),
    Response.json({ ...full, scope: "TEAM", capture_cycle: undefined }),
    Response.json({ ...full, findings: [{ ...finding, path: ["table"] }] }),
  );
  const api = client();
  await api.workspace();
  assert.deepEqual(await api.review(id), full);
  await assert.rejects(api.review(id), { code: "INVALID_RESPONSE" });
  await assert.rejects(api.review(id), { code: "INVALID_RESPONSE" });
});

test("reject mismatched IDs, unsafe TEAM data and inconsistent verdicts", async (t) => {
  mock(
    t,
    ...[
      { ...pass, review_id: other },
      { ...pass, capture_cycle: "PRESENT" },
      { ...pass, verdict: "BLOCK" },
      { ...ticket, status: "UNKNOWN" },
      { ...workspace, capabilities: ["review", "publish"] },
      { ...workspace, active_snapshot_id: id },
      { ...draft, import_id: other },
      { snapshot_id: other, status: "ACTIVE" },
    ].map((data) => Response.json(data)),
  );
  const api = client();
  for (let i = 0; i < 4; i++)
    await assert.rejects(api.review(id), { code: "INVALID_RESPONSE" });
  await assert.rejects(api.workspace(), ApiError);
  await assert.rejects(api.workspace(), ApiError);
  await assert.rejects(api.draft(id), ApiError);
  await assert.rejects(api.snapshot(id), ApiError);
});

test("reject a violation without a citation to its own rule", async (t) => {
  const finding = {
    outcome: "VIOLATION",
    file: "cdc/status.json",
    line: 1,
    reason: "Нарушение",
    rule: "CDC-01",
    sources: [source],
  };
  mock(t, Response.json({ ...pass, verdict: "BLOCK", findings: [finding] }));
  await assert.rejects(client().review(id), { code: "INVALID_RESPONSE" });
});

test("keep fixed failure messages and safe request IDs", async (t) => {
  mock(
    t,
    Response.json({ code: "STALE", request_id: id }, { status: 409 }),
    Response.json(
      { code: "private data", request_id: "private id" },
      { status: 404 },
    ),
  );
  const api = client();
  await assert.rejects(api.review(id), {
    code: "STALE",
    requestId: id,
    status: 409,
  });
  await assert.rejects(
    api.review(id),
    (error) =>
      error instanceof ApiError &&
      error.code === "NOT_FOUND" &&
      error.requestId === undefined &&
      !error.message.includes("private"),
  );
});

test("401 invalidates the session and prevents another request", async (t) => {
  const fetch = mock(
    t,
    Response.json({ code: "UNAUTHENTICATED", request_id: id }, { status: 401 }),
  );
  const reset = t.mock.fn();
  const api = new Api(token, reset, "quiz");
  await assert.rejects(api.workspace(), {
    status: 401,
    code: "UNAUTHENTICATED",
  });
  await assert.rejects(api.workspace(), { name: "AbortError" });
  assert.equal(reset.mock.callCount(), 1);
  assert.equal(fetch.mock.callCount(), 1);
});

test("closing clears in-flight calls and ignores a late answer from the previous identity", async (t) => {
  let resolve!: (response: Response) => void;
  const pending = new Promise<Response>((done) => {
    resolve = done;
  });
  const fetch = t.mock.method(globalThis, "fetch", () => pending);
  const api = client();
  const reading = api.workspace();
  const reviewing = api.review(id);
  api.close();
  assert.ok(fetch.mock.calls.every((c) => c.arguments[1]?.signal?.aborted));
  resolve(Response.json({ code: "UNAUTHENTICATED" }, { status: 401 }));
  await assert.rejects(reading, { name: "AbortError" });
  await assert.rejects(reviewing, { name: "AbortError" });
});

test("the decoder has its own budget and receives multipart data", async (t) => {
  const timeout = t.mock.method(
    AbortSignal,
    "timeout",
    () => new AbortController().signal,
  );
  const fetch = mock(
    t,
    Response.json(draft, { status: 202 }),
    Response.json({ snapshot_id: id, status: "BUILDING" }, { status: 202 }),
  );
  const api = client();
  const file = new File(["sample"], "test.pdf");
  assert.deepEqual(await api.upload(file, "ownership", "TEAM", 2), draft);
  assert.ok(Number(timeout.mock.calls[0]?.arguments[0]) > 105_000);
  const data = fetch.mock.calls[0]?.arguments[1]?.body;
  assert.ok(data instanceof FormData);
  assert.equal(data.get("file"), file);
  assert.equal(data.get("scope_id"), "TEAM");
  assert.equal(data.get("revision"), "2");
  await api.publish(null, [id], [other], "d".repeat(64));
  assert.deepEqual(
    JSON.parse(String(fetch.mock.calls[1]?.arguments[1]?.body)),
    {
      project_id: "quiz",
      ruleset: "d".repeat(64),
      previous_id: null,
      imports: [id],
      approved: [other],
    },
  );
});

const busy = () =>
  Response.json({ code: "CAPACITY", request_id: id }, { status: 429 });
const flush = () => new Promise<void>((resolve) => setImmediate(resolve));

test("retry only the busy import, preserving its body and original deadline", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const accepted = () => Response.json(draft, { status: 202 });
  const fetch = mock(t, busy(), accepted(), busy(), accepted());
  const api = client();
  const file = new File(["sample"], "test.pdf");
  for (const start of [
    () => api.registered("ownership", 2, "d".repeat(64)),
    () => api.upload(file, "ownership", "TEAM", 2),
  ]) {
    const index = fetch.mock.callCount();
    const result = start();
    await flush();
    assert.equal(fetch.mock.callCount(), index + 1);
    t.mock.timers.tick(500);
    assert.deepEqual(await result, draft);
    const [first, retry] = fetch.mock.calls
      .slice(index)
      .map((c) => c.arguments[1]!);
    assert.equal(retry.body, first.body);
    assert.equal(retry.signal, first.signal);
  }
});

test("cap contention retries and return the final busy response", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const fetch = mock(t, ...Array.from({ length: 8 }, busy));
  const result = assert.rejects(
    client().registered("ownership", 2, "d".repeat(64)),
    {
      status: 429,
      code: "CAPACITY",
      requestId: id,
    },
  );
  for (let i = 0; i < 6; i++) {
    await flush();
    t.mock.timers.tick(4000);
  }
  await result;
  assert.equal(fetch.mock.callCount(), 7);
});

test("closing the project interrupts a pending decoder retry", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const fetch = mock(t, busy());
  const api = client();
  const result = assert.rejects(
    api.registered("ownership", 2, "d".repeat(64)),
    { name: "AbortError" },
  );
  await flush();
  api.close();
  await result;
  t.mock.timers.tick(4000);
  assert.equal(fetch.mock.callCount(), 1);
});

test("no automatic replay on other 429s, stale versions or service failures", async (t) => {
  const fetch = mock(
    t,
    busy(),
    new Response("", { status: 429 }),
    Response.json({ code: "STALE" }, { status: 409 }),
    Response.json({ code: "UNAVAILABLE" }, { status: 503 }),
  );
  const api = client();
  await assert.rejects(api.submit(request, "review-key"), { status: 429 });
  for (const status of [429, 409, 503]) {
    await assert.rejects(api.registered("ownership", 2, "d".repeat(64)), {
      status,
    });
  }
  assert.equal(fetch.mock.callCount(), 4);
});

test("a timeout does not invalidate the authenticated session", async (t) => {
  const timer = new AbortController();
  t.mock.method(AbortSignal, "timeout", () => timer.signal);
  mock(t, Response.json(workspace));
  const action = client().workspace();
  timer.abort();
  await assert.rejects(action, { code: "TIMEOUT" });
});

test("validate the content type and PNG signature before returning a crop", async (t) => {
  const png = new Uint8Array([137, 80, 78, 71, 13, 10, 26, 10]);
  const headers = { "Content-Type": "image/png" };
  mock(
    t,
    new Response("<html>", { headers }),
    new Response(png),
    new Response(png, { headers }),
  );
  const api = client();
  await assert.rejects(api.evidence(id), { code: "INVALID_RESPONSE" });
  await assert.rejects(api.evidence(id), { code: "INVALID_RESPONSE" });
  const bytes = await (await api.evidence(id)).arrayBuffer();
  assert.deepEqual(new Uint8Array(bytes), png);
});

test("bind a new session to a project and reject cross-project submissions before fetch", async (t) => {
  const list = [{ project_id: "orders", display_name: "Orders" }];
  const fetch = mock(
    t,
    Response.json({ projects: list }),
    Response.json({ examples: [] }),
  );
  const root = new Api(token, () => assert.fail());
  assert.deepEqual(await root.projects(), list);
  const api = root.select("orders", () => assert.fail());
  root.close();
  assert.deepEqual(await api.examples(), []);
  await assert.rejects(api.submit(request, "client-1"), {
    code: "INVALID_INPUT",
  });
  assert.deepEqual(
    fetch.mock.calls.map((c) => c.arguments[0]),
    ["/v2/projects", "/v2/projects/orders/examples"],
  );
});

test("late replies cannot cross a project switch", async (t) => {
  let done!: (r: Response) => void;
  const deferred = new Promise<Response>((resolve) => {
    done = resolve;
  });
  t.mock.method(globalThis, "fetch", () => deferred);
  const a = client(),
    pending = a.workspace();
  const b = a.select("orders", () => assert.fail());
  a.close();
  done(Response.json(workspace));
  await assert.rejects(pending, { name: "AbortError" });
  await assert.rejects(b.workspace(), { code: "INVALID_RESPONSE" });
});
