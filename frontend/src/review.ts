import {
  ApiError,
  type Api,
  type ReviewRequest,
  type Report,
  type Example,
  type Workspace,
} from "./api.ts";
import { parseDiff, findDiffRow } from "./diff.ts";
import { stages, type Stage } from "./events.ts";

export function requestFromJSON(raw: string, projectId: string): ReviewRequest {
  let data;
  try {
    data = JSON.parse(raw);
  } catch {
    throw new ApiError(422, "INVALID_INPUT");
  }
  if (
    !data ||
    Object.keys(data).sort().join() !==
      "base_sha,diff,head_sha,project_id,task" ||
    data.project_id !== projectId ||
    ![data.base_sha, data.head_sha].every(
      (v) => typeof v === "string" && /^[a-f0-9]{64}$/.test(v),
    ) ||
    typeof data.task !== "string" ||
    !data.task.trim() ||
    Array.from(data.task).length > 2000 ||
    /[\u0000\uD800-\uDFFF]/u.test(data.task)
  )
    throw new ApiError(422, "INVALID_INPUT");
  try {
    parseDiff(data.diff);
  } catch {
    throw new ApiError(422, "INVALID_INPUT");
  }
  return data;
}
export function asInput(example: Example) {
  return { ...example, files: parseDiff(example.request.diff) };
}

// Only a short summary survives "Проверить другую версию" in this tab.
// Never carry the previous task, diff, findings, sources or graph into the new review.
export function versionSummary(input: Example, report: Report) {
  return {
    project: input.request.project_id,
    base: input.request.base_sha,
    head: report.head_sha,
    scope: report.scope,
    revision: report.revision,
    verdict: report.verdict,
    label: versionLabel(input),
  };
}
export function versionLabel(input: Example) {
  return input.id === "local"
    ? "Свой патч"
    : [input.id, input.title].filter(Boolean).join(" · ");
}
export function comparable(
  prior: ReturnType<typeof versionSummary>,
  request: ReviewRequest,
  ws: Pick<Workspace, "project_id" | "scope" | "base_sha" | "revision">,
) {
  return (
    prior.project === ws.project_id &&
    request.project_id === ws.project_id &&
    prior.base === ws.base_sha &&
    request.base_sha === ws.base_sha &&
    prior.scope === ws.scope &&
    prior.revision === ws.revision &&
    prior.head !== request.head_sha
  );
}

export async function execute(
  api: Api,
  input: ReturnType<typeof asInput>,
  key: string,
  progress: (value: string) => void,
  onStage?: (value: Stage) => void,
): Promise<Report> {
  const start = Date.now();
  let review = await api.submit(input.request, key);
  let delay = 600;
  let watch = true;
  while (review.status !== "DONE") {
    if (review.status === "FAILED") throw new ApiError(0, "FAILED");
    progress(review.status === "QUEUED" ? "В очереди" : "Проверяем изменение");
    if (Date.now() - start > 120000) throw new ApiError(0, "TIMEOUT");
    if (watch) {
      watch = false;
      await api.watch(review.review_id, (stage) => {
        onStage?.(stage);
        progress(stages[stage][0]);
      });
    } else {
      await new Promise((resolve) => setTimeout(resolve, delay));
      delay = Math.min(delay * 1.5, 4000);
    }
    review = await api.review(review.review_id);
  }
  if (
    review.head_sha !== input.request.head_sha ||
    review.findings.some((f) => {
      const file = input.files.find((file) => file.path === f.file);
      return !file || findDiffRow(file, f.line) < 0;
    })
  )
    throw new ApiError(0, "INVALID_RESPONSE");
  return review;
}
