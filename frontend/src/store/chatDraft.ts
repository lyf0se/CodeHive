import { create } from "zustand";

export interface ChatDraftReference {
  path: string;
  startLine: number;
  endLine: number;
  code: string;
  language?: string | null;
  /** 评论内容；有时用评论专用提示模板。 */
  note?: string;
  /** 直接作为输入框全文，用于“全部评论发送到会话”等批量场景。 */
  prompt?: string;
}

export interface ChatDraft extends ChatDraftReference {
  id: number;
}

interface ChatDraftState {
  draft: ChatDraft | null;
  setDraft: (draft: ChatDraftReference) => void;
  clearDraft: () => void;
}

let nextId = 0;

/** Diff 选区与 AI 输入框之间的轻量桥：只传递草稿，不自动发送。 */
export const useChatDraftStore = create<ChatDraftState>((set) => ({
  draft: null,
  setDraft: (draft) => {
    nextId += 1;
    set({ draft: { ...draft, id: nextId } });
  },
  clearDraft: () => set({ draft: null }),
}));
