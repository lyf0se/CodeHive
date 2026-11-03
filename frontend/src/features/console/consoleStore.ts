import { create } from "zustand";

export type ConsoleLineKind = "command" | "stdout" | "stderr" | "error" | "info";

export interface ConsoleLine {
  id: string;
  kind: ConsoleLineKind;
  text: string;
  prompt?: string;
}

export interface ConsoleSession {
  id: string;
  lines: ConsoleLine[];
  cwd: string | null;
  shell: string | null;
  version: string | null;
  history: string[];
  running: boolean;
}

export interface WorkspaceConsole {
  sessions: ConsoleSession[];
  activeId: string | null;
}

export const EMPTY_CONSOLE: WorkspaceConsole = { sessions: [], activeId: null };

function newId(): string {
  return typeof crypto !== "undefined" && "randomUUID" in crypto
    ? crypto.randomUUID()
    : Math.random().toString(36).slice(2);
}

export function createSession(): ConsoleSession {
  return {
    id: newId(),
    lines: [],
    cwd: null,
    shell: null,
    version: null,
    history: [],
    running: false,
  };
}

interface ConsoleStore {
  byWorkspace: Record<string, WorkspaceConsole>;
  ensureSession: (workspaceId: string) => void;
  addSession: (workspaceId: string) => void;
  closeSession: (workspaceId: string, sessionId: string) => void;
  setActive: (workspaceId: string, sessionId: string) => void;
  patchSession: (
    workspaceId: string,
    sessionId: string,
    updater: (session: ConsoleSession) => ConsoleSession,
  ) => void;
  appendLine: (
    workspaceId: string,
    sessionId: string,
    kind: ConsoleLineKind,
    text: string,
    prompt?: string,
  ) => void;
  appendOutput: (
    workspaceId: string,
    sessionId: string,
    kind: "stdout" | "stderr",
    text: string,
  ) => void;
  clearSession: (workspaceId: string, sessionId: string) => void;
}

function patchSessionIn(
  state: Record<string, WorkspaceConsole>,
  workspaceId: string,
  sessionId: string,
  updater: (session: ConsoleSession) => ConsoleSession,
): Record<string, WorkspaceConsole> {
  const workspace = state[workspaceId] ?? EMPTY_CONSOLE;
  if (!workspace.sessions.some((session) => session.id === sessionId)) {
    return state;
  }
  return {
    ...state,
    [workspaceId]: {
      ...workspace,
      sessions: workspace.sessions.map((session) =>
        session.id === sessionId ? updater(session) : session,
      ),
    },
  };
}

export const useConsoleStore = create<ConsoleStore>((set) => ({
  byWorkspace: {},
  ensureSession: (workspaceId) =>
    set((state) => {
      const workspace = state.byWorkspace[workspaceId];
      if (workspace?.sessions.length) return state;
      const session = createSession();
      return {
        byWorkspace: {
          ...state.byWorkspace,
          [workspaceId]: { sessions: [session], activeId: session.id },
        },
      };
    }),
  addSession: (workspaceId) =>
    set((state) => {
      const workspace = state.byWorkspace[workspaceId] ?? EMPTY_CONSOLE;
      const session = createSession();
      return {
        byWorkspace: {
          ...state.byWorkspace,
          [workspaceId]: {
            sessions: [...workspace.sessions, session],
            activeId: session.id,
          },
        },
      };
    }),
  closeSession: (workspaceId, sessionId) =>
    set((state) => {
      const workspace = state.byWorkspace[workspaceId] ?? EMPTY_CONSOLE;
      const index = workspace.sessions.findIndex((session) => session.id === sessionId);
      if (index === -1) return state;
      const sessions = workspace.sessions.filter((session) => session.id !== sessionId);
      let activeId = workspace.activeId;
      if (activeId === sessionId) {
        activeId = sessions[Math.max(0, index - 1)]?.id ?? sessions[0]?.id ?? null;
      }
      return {
        byWorkspace: {
          ...state.byWorkspace,
          [workspaceId]: { sessions, activeId },
        },
      };
    }),
  setActive: (workspaceId, sessionId) =>
    set((state) => {
      const workspace = state.byWorkspace[workspaceId] ?? EMPTY_CONSOLE;
      if (!workspace.sessions.some((session) => session.id === sessionId)) return state;
      return {
        byWorkspace: {
          ...state.byWorkspace,
          [workspaceId]: { ...workspace, activeId: sessionId },
        },
      };
    }),
  patchSession: (workspaceId, sessionId, updater) =>
    set((state) => ({
      byWorkspace: patchSessionIn(state.byWorkspace, workspaceId, sessionId, updater),
    })),
  appendLine: (workspaceId, sessionId, kind, text, prompt) =>
    set((state) => ({
      byWorkspace: patchSessionIn(state.byWorkspace, workspaceId, sessionId, (session) => ({
        ...session,
        lines: [...session.lines, { id: newId(), kind, text, prompt }],
      })),
    })),
  appendOutput: (workspaceId, sessionId, kind, text) =>
    set((state) => ({
      byWorkspace: patchSessionIn(state.byWorkspace, workspaceId, sessionId, (session) => {
        const last = session.lines[session.lines.length - 1];
        if (last && last.kind === kind) {
          return {
            ...session,
            lines: [
              ...session.lines.slice(0, -1),
              { ...last, text: last.text + text },
            ],
          };
        }
        return {
          ...session,
          lines: [...session.lines, { id: newId(), kind, text }],
        };
      }),
    })),
  clearSession: (workspaceId, sessionId) =>
    set((state) => ({
      byWorkspace: patchSessionIn(state.byWorkspace, workspaceId, sessionId, (session) => ({
        ...session,
        lines: [],
      })),
    })),
}));
