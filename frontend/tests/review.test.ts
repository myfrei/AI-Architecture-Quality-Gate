import assert from "node:assert/strict";
import test from "node:test";
import { Api, ApiError, type Report, type ReviewRequest } from "../src/api.ts";
import {
  asInput,
  comparable,
  execute,
  requestFromJSON,
  versionSummary,
} from "../src/review.ts";
import { recordStage, type Stage } from "../src/events.ts";

const request: ReviewRequest = {
  project_id: "quiz",
  base_sha: "a".repeat(64),
  head_sha: "b".repeat(64),
  task: "Проверить изменение",
  diff: "--- a/cdc/status.json\n+++ b/cdc/status.json\n@@ -1 +1 @@\n-old\n+new\n",
};
const input = asInput({ id: "local", request });
const api = () =>
  new Api("f".repeat(64), () => assert.fail("Unexpected logout"), "quiz");
const review_id = "f2482e15-5ffd-40e3-bb75-45d1233e554f";
const result = {
  status: "DONE",
  verdict: "PASS",
  review_id,
  scope: "TEAM",
  revision: "team-1",
  explanation_mode: "TEMPLATE",
  head_sha: request.head_sha,
  findings: [],
} satisfies Report;
const key = "browser-1";
const code = (name: string) => (e: unknown) =>
  e instanceof ApiError && e.code === name;

test("accept a Quiz export and reject invalid hashes, labels, fields, task and patch", () => {
  assert.deepEqual(requestFromJSON(JSON.stringify(request), "quiz"), request);
  for (const changes of [
    { task: " " },
    { task: "x".repeat(2001) },
    { verdict: "PASS" },
    { scope: "FULL" },
    { project_id: "demo" },
    { diff: "invalid" },
    { diff: request.diff.trimEnd() },
    { head_sha: "x".repeat(64) },
    { base_sha: request.base_sha.slice(1) },
  ])
    assert.throws(
      () => requestFromJSON(JSON.stringify({ ...request, ...changes }), "quiz"),
      code("INVALID_INPUT"),
    );
  for (const raw of ["null", "{}", "{", "[]"])
    assert.throws(() => requestFromJSON(raw, "quiz"), code("INVALID_INPUT"));
});

test("keep only a result label and version identifiers for a comparable patch", () => {
  const prior = versionSummary(input, result);
  const next = { ...request, head_sha: "c".repeat(64) };
  const workspace = {
    project_id: "quiz",
    base_sha: request.base_sha,
    scope: result.scope,
    revision: result.revision,
  };
  assert.deepEqual(Object.keys(prior).sort(), [
    "base",
    "head",
    "label",
    "project",
    "revision",
    "scope",
    "verdict",
  ]);
  assert.equal(prior.label, "Свой патч");
  assert(comparable(prior, next, workspace));
  assert(!comparable(prior, request, workspace));
  assert(!comparable(prior, { ...next, base_sha: "d".repeat(64) }, workspace));
  assert(!comparable(prior, { ...next, project_id: "different" }, workspace));
  for (const change of [
    { scope: "FULL" as const },
    { revision: "team-2" },
    { revision: null },
    { base_sha: null },
    { project_id: "different" },
  ])
    assert(!comparable(prior, next, { ...workspace, ...change }));
});

test("separate repeated retrieval in one attempt from a worker restart", () => {
  const seen: Stage[] = ["authorize", "retrieve", "graph"];
  assert.deepEqual(recordStage(seen, "retrieve"), [...seen, "retrieve"]);
  assert.deepEqual(recordStage(seen, "authorize"), ["authorize"]);
  assert.deepEqual(seen, ["authorize", "retrieve", "graph"]);
});

test("poll the original ticket without submitting twice", async (t) => {
  const responses = [
    Response.json({ review_id, status: "QUEUED" }, { status: 202 }),
    Response.json({}, { status: 404 }),
    Response.json({ review_id, status: "RUNNING" }),
    Response.json(result),
  ];
  const calls = t.mock.method(globalThis, "fetch", async () =>
    responses.shift()!,
  );
  const progress: string[] = [];
  assert.deepEqual(
    await execute(api(), input, key, (v) => progress.push(v)),
    result,
  );
  assert.deepEqual(progress, ["В очереди", "Проверяем изменение"]);
  assert.deepEqual(
    calls.mock.calls.map((c) => c.arguments[0]),
    [
      "/v2/projects/quiz/reviews",
      "/v2/projects/quiz/reviews/" + review_id + "/events",
      "/v2/projects/quiz/reviews/" + review_id,
      "/v2/projects/quiz/reviews/" + review_id,
    ],
  );
});

test("read split SSE records, then authenticate the final GET separately", async (t) => {
  const encoder = new TextEncoder();
  const body = new ReadableStream({
    start(controller) {
      for (const message of [
        ": connected\r",
        "\n\r\nevent: st",
        "age\r\ndata: retrieve\r\n\r",
        "\nevent: stage\ndata: graph\n\nevent: end\ndata: recheck\n\n",
      ]) {
        controller.enqueue(encoder.encode(message));
      }
      controller.close();
    },
  });
  const responses = [
    Response.json({ review_id, status: "QUEUED" }, { status: 202 }),
    new Response(body, {
      headers: { "Content-Type": "text/event-stream; charset=utf-8" },
    }),
    Response.json(result),
  ];
  const calls = t.mock.method(globalThis, "fetch", async () =>
    responses.shift()!,
  );
  const steps: string[] = [];
  const observed: Stage[] = [];
  assert.deepEqual(
    await execute(
      api(),
      input,
      key,
      (v) => steps.push(v),
      (v) => observed.push(v),
    ),
    result,
  );
  assert.deepEqual(steps, [
    "В очереди",
    "Ищем основания в документах",
    "Проверяем связи в графе",
  ]);
  assert.deepEqual(observed, ["retrieve", "graph"]);
  assert.equal(calls.mock.calls.length, 3);
  for (const call of calls.mock.calls.slice(1)) {
    const [url, init] = call.arguments;
    assert.ok(!String(url).includes("f".repeat(64)));
    assert.equal(
      init?.headers instanceof Headers && init.headers.get("Authorization"),
      "Bearer " + "f".repeat(64),
    );
    assert.equal(init?.method, "GET");
  }
});
test("never render arbitrary SSE data or accept a report after revocation", async (t) => {
  const responses = [
    Response.json({ review_id, status: "RUNNING" }, { status: 202 }),
    new Response(
      "event: stage\ndata: guard\n\nevent: stage\ndata: SECRET BLOCK\n\n",
      { headers: { "Content-Type": "text/event-stream" } },
    ),
    Response.json({ code: "STALE" }, { status: 409 }),
  ];
  t.mock.method(globalThis, "fetch", async () => responses.shift()!);
  const steps: string[] = [];
  await assert.rejects(
    execute(api(), input, key, (v) => steps.push(v)),
    code("STALE"),
  );
  assert.deepEqual(steps, [
    "Проверяем изменение",
    "Проверяем ссылки и права доступа",
  ]);
});

test("discard a replay for another head, file or line", async (t) => {
  const bad = { ...result, verdict: "REVIEW" };
  const finding = {
    outcome: "UNCERTAIN",
    file: "cdc/status.json",
    line: 1,
    reason: "Нужна сверка",
    sources: [],
  };
  const responses = [
    { ...result, head_sha: request.base_sha },
    { ...bad, findings: [{ ...finding, file: "cdc/other.json" }] },
    { ...bad, findings: [{ ...finding, line: 2 }] },
  ];
  t.mock.method(globalThis, "fetch", async () =>
    Response.json(responses.shift()),
  );
  for (let i = 0; i < 3; i++)
    await assert.rejects(
      execute(api(), input, key, () => {}),
      code("INVALID_RESPONSE"),
    );
});

test("failed, stale and unavailable checks never return a verdict", async (t) => {
  const responses = [
    Response.json({ review_id, status: "FAILED" }, { status: 202 }),
    Response.json({ code: "STALE" }, { status: 409 }),
    Response.json({}, { status: 503 }),
  ];
  t.mock.method(globalThis, "fetch", async () => responses.shift()!);
  for (const error of ["FAILED", "STALE", "UNAVAILABLE"])
    await assert.rejects(
      execute(api(), input, key, () => {}),
      code(error),
    );
});
