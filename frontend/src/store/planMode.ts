import { create } from "zustand";

/** 计划模式（对齐 DSH 的 /plan）：只读研究 + 输出计划，不修改文件。 */
interface PlanModeState {
  enabled: boolean;
  setEnabled: (enabled: boolean) => void;
  toggle: () => void;
}

export const usePlanModeStore = create<PlanModeState>((set, get) => ({
  enabled: false,
  setEnabled: (enabled) => set({ enabled }),
  toggle: () => set({ enabled: !get().enabled }),
}));
