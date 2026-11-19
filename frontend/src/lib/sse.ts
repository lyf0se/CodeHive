/**
 * SSE 帧解析（CR-19b）：聊天流与控制台流共用，避免两处各写一份解析循环。
 *
 * 语义与拆分前逐字保持一致：
 * - 帧之间以空行（`\n\n`）分隔，兼容 `\r\n`；
 * - 忽略没有 `data:` 的帧；
 * - 支持解析标准 SSE 的 `id:` 字段（用于断线增量续订）；
 * - `data` 不是合法 JSON 时静默跳过，不抛裸 `SyntaxError`；
 * - 解码 / 读取 / 释放 reader 锁的顺序不变。
 */
export interface SSEMessage {
  id?: string;
  event: string;
  payload: Record<string, unknown>;
}

function parseSSEFrame(raw: string): SSEMessage | null {
  let id: string | undefined = undefined;
  let event = "message";
  const data: string[] = [];
  for (const line of raw.split("\n")) {
    if (line.startsWith("id:")) id = line.slice(3).trim();
    else if (line.startsWith("event:")) event = line.slice(6).trim();
    else if (line.startsWith("data:")) data.push(line.slice(5).trimStart());
  }
  if (!data.length) return null;
  try {
    return {
      id,
      event,
      payload: JSON.parse(data.join("\n")) as Record<string, unknown>,
    };
  } catch {
    return null;
  }
}

export async function* readSSE(response: Response): AsyncGenerator<SSEMessage> {
  const reader = response.body!.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true }).replace(/\r\n/g, "\n");
      let index = buffer.indexOf("\n\n");
      while (index !== -1) {
        const message = parseSSEFrame(buffer.slice(0, index));
        if (message) yield message;
        buffer = buffer.slice(index + 2);
        index = buffer.indexOf("\n\n");
      }
    }
    if (buffer.trim()) {
      const message = parseSSEFrame(buffer);
      if (message) yield message;
    }
  } finally {
    reader.releaseLock();
  }
}
