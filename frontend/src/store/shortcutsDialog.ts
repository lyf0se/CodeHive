import { create } from "zustand";

/** 快捷键速查弹窗的全局开关（Ctrl+/ 与设置页共用）。 */
interface ShortcutsDialogState {
  open: boolean;
  setOpen: (open: boolean) => void;
}

export const useShortcutsDialog = create<ShortcutsDialogState>((set) => ({
  open: false,
  setOpen: (open) => set({ open }),
}));
