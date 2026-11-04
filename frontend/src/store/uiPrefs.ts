/**
 * 应用级偏好（对照 DeepSeek Harness 的「通用设置」页移植）。
 *
 * 与工作区无关、只影响本机界面的选项：默认权限、字号、工作步骤展示方式、
 * 步骤收起时机、是否显示代码工作视图。存 localStorage，刷新后保持。
 */
import { create } from "zustand";

export type WorkStepsMode = "concise" | "standard" | "detailed";
export type CollapseTiming = "afterAnswer" | "manual";
export type PreferredApproval = "ask" | "auto" | "full";

export interface UiPrefs {
  /** 新会话默认权限模式（与对话输入框的权限选择一致）。 */
  approvalMode: PreferredApproval;
  /** 工作步骤展示：简洁 / 标准 / 详细。 */
  workSteps: WorkStepsMode;
  /** 工作步骤何时自动收起。 */
  collapseTiming: CollapseTiming;
  /** 回答下方是否展示代码工作视图（改动文件 / 运行卡片）。 */
  showCodeWork: boolean;
}

const STORAGE_KEY = "codehive-ui-prefs";

export const UI_PREFS_DEFAULTS: UiPrefs = {
  approvalMode: "ask",
  workSteps: "standard",
  collapseTiming: "afterAnswer",
  showCodeWork: true,
};

function readPrefs(): UiPrefs {
  if (typeof window === "undefined") return UI_PREFS_DEFAULTS;
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (!raw) return UI_PREFS_DEFAULTS;
    const parsed = JSON.parse(raw) as Partial<UiPrefs>;
    return {
      approvalMode:
        parsed.approvalMode === "auto" || parsed.approvalMode === "full"
          ? parsed.approvalMode
          : "ask",
      workSteps:
        parsed.workSteps === "concise" || parsed.workSteps === "detailed"
          ? parsed.workSteps
          : "standard",
      collapseTiming: parsed.collapseTiming === "manual" ? "manual" : "afterAnswer",
      showCodeWork: parsed.showCodeWork !== false,
    };
  } catch {
    return UI_PREFS_DEFAULTS;
  }
}

interface UiPrefsState extends UiPrefs {
  setApprovalMode: (mode: PreferredApproval) => void;
  setWorkSteps: (mode: WorkStepsMode) => void;
  setCollapseTiming: (timing: CollapseTiming) => void;
  setShowCodeWork: (value: boolean) => void;
  reset: () => void;
}

const initial = typeof window === "undefined" ? UI_PREFS_DEFAULTS : readPrefs();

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
      approvalMode: next.approvalMode,
      workSteps: next.workSteps,
      collapseTiming: next.collapseTiming,
      showCodeWork: next.showCodeWork,
    };
    persist(snapshot);
    set(patch);
  };
  return {
    ...initial,
    setApprovalMode: (approvalMode) => commit({ approvalMode }),
    setWorkSteps: (workSteps) => commit({ workSteps }),
    setCollapseTiming: (collapseTiming) => commit({ collapseTiming }),
    setShowCodeWork: (showCodeWork) => commit({ showCodeWork }),
    reset: () => {
      persist(UI_PREFS_DEFAULTS);
      set(UI_PREFS_DEFAULTS);
    },
  };
});
