import { create } from "zustand";

/** 容器强隔离开关：开启后本次请求强制通过 Docker 沙箱执行命令（对应后端 require_isolation）。 */
interface IsolationModeState {
  enabled: boolean;
  setEnabled: (enabled: boolean) => void;
  toggle: () => void;
}

export const useIsolationModeStore = create<IsolationModeState>((set, get) => ({
  enabled: false,
  setEnabled: (enabled) => set({ enabled }),
  toggle: () => set({ enabled: !get().enabled }),
}));
