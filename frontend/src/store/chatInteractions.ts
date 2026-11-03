import { create } from "zustand";

export interface ChatInteractionRecord {
  id: string;
  workspaceId: string;
  conversationId: string;
  kind: "approval" | "question";
  tool?: string;
  args?: string;
  question?: string;
  options?: string[];
  approved?: boolean;
  answer?: string;
  createdAt: string;
}

export const CHAT_INTERACTIONS_KEY = "codehive-chat-interactions";
const MAX_RECORDS = 200;

function readRecords(): ChatInteractionRecord[] {
  if (typeof window === "undefined") return [];
  try {
    const raw = window.localStorage.getItem(CHAT_INTERACTIONS_KEY);
    if (!raw) return [];
    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed.filter((item): item is ChatInteractionRecord => {
      if (!item || typeof item !== "object") return false;
      const value = item as Record<string, unknown>;
      return (
        typeof value.id === "string" &&
        typeof value.workspaceId === "string" &&
        typeof value.conversationId === "string" &&
        (value.kind === "approval" || value.kind === "question") &&
        typeof value.createdAt === "string"
      );
    });
  } catch {
    return [];
  }
}

function persist(records: ChatInteractionRecord[]) {
  try {
    window.localStorage.setItem(
      CHAT_INTERACTIONS_KEY,
      JSON.stringify(records),
    );
  } catch {
    /* private mode */
  }
}

interface ChatInteractionState {
  records: ChatInteractionRecord[];
  add: (record: Omit<ChatInteractionRecord, "createdAt">) => void;
}

/** 已处理的审批/提问；按会话展示，刷新后仍能看到。 */
export const useChatInteractions = create<ChatInteractionState>((set, get) => ({
  records: readRecords(),
  add: (record) => {
    const next = [
      ...get().records.filter((item) => item.id !== record.id),
      { ...record, createdAt: new Date().toISOString() },
    ].slice(-MAX_RECORDS);
    persist(next);
    set({ records: next });
  },
}));

export function interactionsFor(
  records: ChatInteractionRecord[],
  workspaceId: string,
  conversationId: string,
): ChatInteractionRecord[] {
  return records
    .filter(
      (item) =>
        item.workspaceId === workspaceId &&
        item.conversationId === conversationId,
    )
    .sort((a, b) => a.createdAt.localeCompare(b.createdAt));
}
