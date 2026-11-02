import { create } from "zustand";

export interface DiffComment {
  id: string;
  workspaceId: string;
  path: string;
  startLine: number;
  endLine: number;
  code: string;
  language?: string | null;
  note: string;
  createdAt: string;
}

export const DIFF_COMMENTS_KEY = "codehive-diff-comments";

function readComments(): DiffComment[] {
  if (typeof window === "undefined") return [];
  try {
    const raw = window.localStorage.getItem(DIFF_COMMENTS_KEY);
    if (!raw) return [];
    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed.filter((item): item is DiffComment => {
      if (!item || typeof item !== "object") return false;
      const value = item as Record<string, unknown>;
      return (
        typeof value.id === "string" &&
        typeof value.workspaceId === "string" &&
        typeof value.path === "string" &&
        typeof value.startLine === "number" &&
        typeof value.endLine === "number" &&
        typeof value.code === "string" &&
        typeof value.note === "string" &&
        typeof value.createdAt === "string"
      );
    });
  } catch {
    return [];
  }
}

function persist(comments: DiffComment[]) {
  try {
    window.localStorage.setItem(DIFF_COMMENTS_KEY, JSON.stringify(comments));
  } catch {
    /* private mode */
  }
}

function newId() {
  if (typeof crypto !== "undefined" && "randomUUID" in crypto) {
    return crypto.randomUUID();
  }
  return `${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

interface DiffCommentState {
  comments: DiffComment[];
  addComment: (input: Omit<DiffComment, "id" | "createdAt">) => DiffComment;
  removeComment: (id: string) => void;
  clearPath: (workspaceId: string, path: string) => void;
}

/** Diff 行评论存在浏览器本地；不依赖后端，刷新后仍在。 */
export const useDiffComments = create<DiffCommentState>((set, get) => ({
  comments: readComments(),
  addComment: (input) => {
    const comment: DiffComment = {
      ...input,
      id: newId(),
      createdAt: new Date().toISOString(),
    };
    const comments = [...get().comments, comment];
    persist(comments);
    set({ comments });
    return comment;
  },
  removeComment: (id) => {
    const comments = get().comments.filter((item) => item.id !== id);
    persist(comments);
    set({ comments });
  },
  clearPath: (workspaceId, path) => {
    const comments = get().comments.filter(
      (item) => !(item.workspaceId === workspaceId && item.path === path),
    );
    persist(comments);
    set({ comments });
  },
}));

export function commentsFor(
  comments: DiffComment[],
  workspaceId: string,
  path: string,
): DiffComment[] {
  return comments
    .filter((item) => item.workspaceId === workspaceId && item.path === path)
    .sort((a, b) => a.startLine - b.startLine || a.createdAt.localeCompare(b.createdAt));
}
