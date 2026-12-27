export const stages = {
  authorize: ["Проверяем права доступа", "Проверка прав доступа"],
  retrieve: ["Ищем основания в документах", "Поиск оснований в документах"],
  graph: ["Проверяем связи в графе", "Проверка связей в графе"],
  decide: ["Сверяем изменение с правилами", "Сверка с правилами проекта"],
  explain: ["Готовим пояснение", "Подготовка пояснения"],
  guard: [
    "Проверяем ссылки и права доступа",
    "Проверка ссылок и доступа к отчёту",
  ],
} as const;
export type Stage = keyof typeof stages;

// A new attempt starts with authorize. A second retrieval in one attempt is legitimate.
export function recordStage(seen: Stage[], stage: Stage): Stage[] {
  return stage === "authorize" ? [stage] : [...seen, stage];
}

// This endpoint sends only short ASCII records. Unknown fields are never rendered.
export async function readStages(
  response: Response,
  progress: (stage: Stage) => void,
  signal: AbortSignal,
) {
  if (!response.body) return;
  const reader = response.body.getReader();
  const decoder = new TextDecoder("utf-8", { fatal: true });
  let buffer = "";
  let size = 0;
  try {
    for (;;) {
      const { value, done } = await reader.read();
      signal.throwIfAborted();
      if (done || (size += value.length) > 2048) return;
      buffer += decoder.decode(value, { stream: true });
      buffer = buffer.replaceAll("\r\n", "\n");
      let split: number;
      while ((split = buffer.indexOf("\n\n")) !== -1) {
        const record = buffer.slice(0, split);
        buffer = buffer.slice(split + 2);
        if (record === ": connected") continue;
        const stage = /^event: stage\ndata: ([a-z]+)$/.exec(record)?.[1];
        if (!stage || !Object.hasOwn(stages, stage)) return;
        signal.throwIfAborted();
        progress(stage as Stage);
      }
    }
  } finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}
