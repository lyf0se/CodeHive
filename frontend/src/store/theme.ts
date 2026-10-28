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
    ?.setAttribute("content", theme === "dark" ? "#0d1117" : "#ffffff");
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
    accent: "#58a6ff",
    mint: "#3fb950",
    amber: "#d29922",
    rose: "#f85149",
    violet: "#bc8cff",
    muted: "#8b949e",
    grid: "rgba(240,246,252,0.08)",
    cursor: "rgba(240,246,252,0.04)",
    tick: "#8b949e",
    tooltip: "#161b22",
    border: "#30363d",
  },
  light: {
    accent: "#0969da",
    mint: "#1a7f37",
    amber: "#9a6700",
    rose: "#cf222e",
    violet: "#8250df",
    muted: "#656d76",
    grid: "rgba(31,35,40,0.09)",
    cursor: "rgba(31,35,40,0.04)",
    tick: "#656d76",
    tooltip: "#ffffff",
    border: "#d0d7de",
  },
};
