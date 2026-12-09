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

/**
 * 切换主题时不能让全页元素各自跑颜色过渡：几百个 transition-colors 同时开始，
 * 主线程要连续多帧做样式重算，切换会明显卡一下。
 *
 * 这里有两条路径：
 *  - 支持 View Transition 的浏览器：整页旧态截图与新态做一次合成层交叉淡入，
 *    过渡由 GPU 完成，页面本身只重算一次样式；
 *  - 其余情况：先给根节点打上 data-theme-switching（CSS 里关掉所有过渡），
 *    切换完成后的下一帧再撤掉，切换就是一次瞬时重绘。
 */
function commitTheme(root: HTMLElement, theme: ResolvedTheme) {
  root.dataset.theme = theme;
  root.style.colorScheme = theme;
  document
    .querySelector('meta[name="theme-color"]')
    ?.setAttribute("content", theme === "dark" ? "#090c12" : "#ffffff");
}

export function applyTheme(theme: ResolvedTheme) {
  if (typeof document === "undefined") return;
  const root = document.documentElement;
  const changed = root.dataset.theme !== theme;
  if (!changed) {
    commitTheme(root, theme);
    return;
  }

  const reduced =
    typeof window.matchMedia === "function" &&
    window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const doc = document as Document & {
    startViewTransition?: (callback: () => void) => { finished: Promise<void> };
  };

  if (!reduced && typeof doc.startViewTransition === "function") {
    try {
      doc.startViewTransition(() => commitTheme(root, theme));
      return;
    } catch {
      // 个别环境（无头浏览器、被策略禁用）会抛错，退回瞬时切换。
    }
  }

  root.dataset.themeSwitching = "true";
  commitTheme(root, theme);
  // 两帧后再撤：等浏览器完成这次无过渡的重绘，避免撤掉时把过渡补回来。
  window.requestAnimationFrame(() => {
    window.requestAnimationFrame(() => {
      delete root.dataset.themeSwitching;
    });
  });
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
