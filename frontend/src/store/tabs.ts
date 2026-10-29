import { create } from "zustand";

const STORAGE_KEY = "codehive" + "-tabs";
const MAX_TABS = 12;

type TabsByWorkspace = Record<string, string[]>;

function load(): TabsByWorkspace {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    const parsed = raw ? (JSON.parse(raw) as TabsByWorkspace) : {};
    return typeof parsed === "object" && parsed ? parsed : {};
  } catch {
    return {};
  }
}

function save(tabs: TabsByWorkspace): void {
  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify(tabs));
  } catch {
    /* private mode */
  }
}

interface TabsState {
  tabs: TabsByWorkspace;
  open: (workspaceId: string, path: string) => void;
  close: (workspaceId: string, path: string) => void;
}

export const useTabsStore = create<TabsState>((set, get) => ({
  tabs: load(),
  open: (workspaceId, path) => {
    const current = get().tabs[workspaceId] ?? [];
    if (current.includes(path)) return;
    const next = { ...get().tabs, [workspaceId]: [...current, path].slice(-MAX_TABS) };
    save(next);
    set({ tabs: next });
  },
  close: (workspaceId, path) => {
    const current = get().tabs[workspaceId] ?? [];
    const next = { ...get().tabs, [workspaceId]: current.filter((item) => item !== path) };
    save(next);
    set({ tabs: next });
  },
}));
