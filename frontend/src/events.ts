const labels = {
  authorize: "Проверяем права доступа",
  retrieve: "Ищем основания в документах",
  graph: "Проверяем связи в графе",
  decide: "Сверяем изменение с правилами",
  explain: "Готовим пояснение",
  guard: "Проверяем ссылки и права доступа",
};

// This endpoint sends only short ASCII records. Unknown fields are never rendered.
export async function readStages(
  response: Response,
  progress: (message: string) => void,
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
        if (!stage || !Object.hasOwn(labels, stage)) return;
        signal.throwIfAborted();
        progress(labels[stage as keyof typeof labels]);
      }
    }
  } finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}
