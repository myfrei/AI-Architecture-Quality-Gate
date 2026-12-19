import assert from "node:assert/strict";
import test from "node:test";
import { Api, ApiError, type ReviewRequest } from "../src/api.ts";
import { asInput, execute, requestFromJSON } from "../src/review.ts";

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
};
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

test("poll the original ticket without submitting twice", async (t) => {
  const responses = [
    Response.json({ review_id, status: "QUEUED" }, { status: 202 }),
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
      "/v2/projects/quiz/reviews/" + review_id,
      "/v2/projects/quiz/reviews/" + review_id,
    ],
  );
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
