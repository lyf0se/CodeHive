import { create } from "zustand";

export type ThemeMode = "system" | "light" | "dark";
export type ResolvedTheme = "light" | "dark";

const STORAGE_KEY = "codehive-theme";

export const THEME_MODES = [
  { value: "system", labelKey: "theme.system", hintKey: "theme.systemHint" },
  { value: "light", labelKey: "theme.light", hintKey: "theme.lightHint" },
  { value: "dark", labelKey: "theme.dark", hintKey: "theme.darkHint" },
] as const;

function systemTheme(): ResolvedTheme {
  if (typeof window === "undefined") return "dark";
  return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}

function readMode(): ThemeMode {
  if (typeof window === "undefined") return "system";
  try {
    const value = window.localStorage.getItem(STORAGE_KEY);
    if (value === "light" || value === "dark" || value === "system") return value;
  } catch {
    // localStorage can be unavailable in hardened browser contexts.
  }
  return "system";
}

export function resolveTheme(mode: ThemeMode): ResolvedTheme {
  return mode === "system" ? systemTheme() : mode;
}

export function applyTheme(theme: ResolvedTheme) {
  if (typeof document === "undefined") return;
  const root = document.documentElement;
  root.dataset.theme = theme;
  root.style.colorScheme = theme;
  document
    .querySelector('meta[name="theme-color"]')
    ?.setAttribute("content", theme === "dark" ? "#090c12" : "#ffffff");
}

interface ThemeState {
  mode: ThemeMode;
  resolved: ResolvedTheme;
  setMode: (mode: ThemeMode) => void;
  cycle: () => void;
  syncSystem: () => void;
}

const initialMode = readMode();

export const useThemeStore = create<ThemeState>((set, get) => ({
  mode: initialMode,
  resolved: resolveTheme(initialMode),
  setMode: (mode) => {
    const resolved = resolveTheme(mode);
    try {
      window.localStorage.setItem(STORAGE_KEY, mode);
    } catch {
      // Ignore quota / privacy-mode failures; the in-memory choice still works.
    }
    applyTheme(resolved);
    set({ mode, resolved });
  },
  cycle: () => {
    const order: ThemeMode[] = ["system", "light", "dark"];
    const next = order[(order.indexOf(get().mode) + 1) % order.length];
    get().setMode(next);
  },
  syncSystem: () => {
    const resolved = resolveTheme(get().mode);
    applyTheme(resolved);
    set({ resolved });
  },
}));

export const CHART_PALETTE: Record<
  ResolvedTheme,
  {
    accent: string;
    mint: string;
    amber: string;
    rose: string;
    violet: string;
    muted: string;
    grid: string;
    cursor: string;
    tick: string;
    tooltip: string;
    border: string;
  }
> = {
  dark: {
    accent: "#38bdf8",
    mint: "#34d399",
    amber: "#fbbf24",
    rose: "#fb7185",
    violet: "#a78bfa",
    muted: "#94a3b8",
    grid: "rgba(148,163,184,0.09)",
    cursor: "rgba(148,163,184,0.05)",
    tick: "#94a3b8",
    tooltip: "#131823",
    border: "#2a3447",
  },
  light: {
    accent: "#0284c7",
    mint: "#059669",
    amber: "#b45309",
    rose: "#e11d48",
    violet: "#7c3aed",
    muted: "#64748b",
    grid: "rgba(15,23,42,0.08)",
    cursor: "rgba(15,23,42,0.04)",
    tick: "#64748b",
    tooltip: "#ffffff",
    border: "#cbd5e1",
  },
};
