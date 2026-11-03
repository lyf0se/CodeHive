import { create } from "zustand";

export type ApprovalMode = "ask" | "auto" | "full";

export const APPROVAL_MODE_KEY = "codehive-" + "approval-mode";

export const APPROVAL_MODES: {
  value: ApprovalMode;
  labelKey: string;
  hintKey: string;
}[] = [
  { value: "ask", labelKey: "chat.approvalAsk", hintKey: "chat.approvalAskHint" },
  { value: "auto", labelKey: "chat.approvalAuto", hintKey: "chat.approvalAutoHint" },
  { value: "full", labelKey: "chat.approvalFull", hintKey: "chat.approvalFullHint" },
];

function readMode(): ApprovalMode {
  if (typeof window === "undefined") return "ask";
  try {
    const value = window.localStorage.getItem(APPROVAL_MODE_KEY);
    if (value === "ask" || value === "auto" || value === "full") return value;
  } catch {
    /* private mode */
  }
  return "ask";
}

interface ApprovalModeState {
  mode: ApprovalMode;
  setMode: (mode: ApprovalMode) => void;
}

/** 输入框左下角的访问权限；选择“完全访问”前必须经过确认弹窗。 */
export const useApprovalMode = create<ApprovalModeState>((set) => ({
  mode: readMode(),
  setMode: (mode) => {
    try {
      window.localStorage.setItem(APPROVAL_MODE_KEY, mode);
    } catch {
      /* private mode */
    }
    set({ mode });
  },
}));
