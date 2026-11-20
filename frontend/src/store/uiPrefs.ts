/**
 * 应用级偏好（对照 DeepSeek Harness 的「通用设置」页移植）。
 *
 * 与工作区无关、只影响本机界面的选项：默认权限、字号、工作步骤展示方式、
 * 步骤收起时机、是否显示代码工作视图。存 localStorage，刷新后保持。
 */
import { create } from "zustand";

export type WorkStepsMode = "concise" | "standard" | "detailed";
export type CollapseTiming = "afterAnswer" | "manual";
export type TerminalShellMode = "powershell" | "pwsh" | "bash" | "git_bash" | "cmd";

export const TERMINAL_SHELL_MODES: readonly TerminalShellMode[] = [
  "powershell",
  "pwsh",
  "bash",
  "git_bash",
  "cmd",
] as const;

function normalizeTerminalShell(value: unknown): TerminalShellMode {
  if (
    typeof value === "string" &&
    (TERMINAL_SHELL_MODES as readonly string[]).includes(value)
  ) {
    return value as TerminalShellMode;
  }
  return "powershell";
}

export interface UiPrefs {
  /** 会话正文的字号（px，12–18），对齐 DSH 的「字号大小」。 */
  chatFontSize: number;
  /** 工作步骤展示：简洁 / 标准 / 详细。 */
  workSteps: WorkStepsMode;
  /** 工作步骤何时自动收起。 */
  collapseTiming: CollapseTiming;
  /** 回答下方是否展示代码工作视图（改动文件 / 运行卡片）。 */
  showCodeWork: boolean;
  /** Agent 终端命令工具（pwsh）默认使用的终端 Shell（默认 powershell）。 */
  terminalShell: TerminalShellMode;
}

const STORAGE_KEY = "codehive-ui-prefs";

export const UI_PREFS_DEFAULTS: UiPrefs = {
  chatFontSize: 14,
  workSteps: "standard",
  collapseTiming: "afterAnswer",
  showCodeWork: true,
  terminalShell: "powershell",
};

export const CHAT_FONT_MIN = 12;
export const CHAT_FONT_MAX = 18;

function clampFont(value: unknown): number {
  const parsed = Number(value);
  if (!Number.isFinite(parsed)) return UI_PREFS_DEFAULTS.chatFontSize;
  return Math.min(CHAT_FONT_MAX, Math.max(CHAT_FONT_MIN, Math.round(parsed)));
}

function applyChatFont(size: number) {
  if (typeof document === "undefined") return;
  document.documentElement.style.setProperty("--chat-font-size", `${size}px`);
}

function readPrefs(): UiPrefs {
  if (typeof window === "undefined") return UI_PREFS_DEFAULTS;
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (!raw) return UI_PREFS_DEFAULTS;
    const parsed = JSON.parse(raw) as Partial<UiPrefs>;
    return {
      chatFontSize: clampFont(parsed.chatFontSize),
      workSteps:
        parsed.workSteps === "concise" || parsed.workSteps === "detailed"
          ? parsed.workSteps
          : "standard",
      collapseTiming: parsed.collapseTiming === "manual" ? "manual" : "afterAnswer",
      showCodeWork: parsed.showCodeWork !== false,
      terminalShell: normalizeTerminalShell(parsed.terminalShell),
    };
  } catch {
    return UI_PREFS_DEFAULTS;
  }
}

interface UiPrefsState extends UiPrefs {
  setChatFontSize: (size: number) => void;
  setWorkSteps: (mode: WorkStepsMode) => void;
  setCollapseTiming: (timing: CollapseTiming) => void;
  setShowCodeWork: (value: boolean) => void;
  setTerminalShell: (shell: TerminalShellMode) => void;
  reset: () => void;
}

const initial = typeof window === "undefined" ? UI_PREFS_DEFAULTS : readPrefs();
if (typeof window !== "undefined") applyChatFont(initial.chatFontSize);

function persist(next: UiPrefs) {
  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify(next));
  } catch {
    /* 私有模式下忽略 */
  }
}

export const useUiPrefs = create<UiPrefsState>((set, get) => {
  const commit = (patch: Partial<UiPrefs>) => {
    const next = { ...get(), ...patch };
    const snapshot: UiPrefs = {
      chatFontSize: next.chatFontSize,
      workSteps: next.workSteps,
      collapseTiming: next.collapseTiming,
      showCodeWork: next.showCodeWork,
      terminalShell: next.terminalShell,
    };
    persist(snapshot);
    set(patch);
  };
  return {
    ...initial,
    setChatFontSize: (size) => {
      const chatFontSize = clampFont(size);
      applyChatFont(chatFontSize);
      commit({ chatFontSize });
    },
    setWorkSteps: (workSteps) => commit({ workSteps }),
    setCollapseTiming: (collapseTiming) => commit({ collapseTiming }),
    setShowCodeWork: (showCodeWork) => commit({ showCodeWork }),
    setTerminalShell: (shell) => commit({ terminalShell: normalizeTerminalShell(shell) }),
    reset: () => {
      applyChatFont(UI_PREFS_DEFAULTS.chatFontSize);
      persist(UI_PREFS_DEFAULTS);
      set(UI_PREFS_DEFAULTS);
    },
  };
});
