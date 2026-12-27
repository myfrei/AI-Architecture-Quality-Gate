import {
  ApiError,
  type Api,
  type ReviewRequest,
  type Report,
  type Example,
} from "./api.ts";
import { parseDiff, findDiffRow } from "./diff.ts";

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

export async function execute(
  api: Api,
  input: ReturnType<typeof asInput>,
  key: string,
  progress: (value: string) => void,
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
      await api.watch(review.review_id, progress);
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
