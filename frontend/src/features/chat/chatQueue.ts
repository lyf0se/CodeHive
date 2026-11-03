export interface QueuedMessage {
  id: string;
  text: string;
  workspaceId: string;
  conversationId?: string;
}

export type QueueMap = Record<string, QueuedMessage[]>;

export const QUEUE_STORAGE_KEY = ["codehive", "chat", "queue"].join("-");
export const NEW_SESSION_KEY = "__new__";

export function queueKey(
  workspaceId: string | undefined,
  conversationId: string | null | undefined,
): string {
  return `${workspaceId ?? ""}:${conversationId ?? NEW_SESSION_KEY}`;
}

function isQueuedMessage(value: unknown): value is QueuedMessage {
  if (!value || typeof value !== "object") return false;
  const item = value as Partial<QueuedMessage>;
  return (
    typeof item.id === "string" &&
    typeof item.text === "string" &&
    typeof item.workspaceId === "string"
  );
}

export function readQueues(): QueueMap {
  if (typeof window === "undefined") return {};
  try {
    const raw = window.localStorage.getItem(QUEUE_STORAGE_KEY);
    if (!raw) return {};
    const parsed: unknown = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return {};
    const result: QueueMap = {};
    for (const [key, value] of Object.entries(parsed as Record<string, unknown>)) {
      if (!Array.isArray(value)) continue;
      result[key] = value.filter(isQueuedMessage);
    }
    return result;
  } catch {
    return {};
  }
}

export function writeQueues(value: QueueMap): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(QUEUE_STORAGE_KEY, JSON.stringify(value));
  } catch {
    /* private mode */
  }
}
