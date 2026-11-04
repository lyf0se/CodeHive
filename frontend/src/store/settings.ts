import { create } from "zustand";

export type SettingsSection =
  | "general"
  | "appearance"
  | "chat"
  | "ai"
  | "memory"
  | "skills"
  | "mcp"
  | "security"
  | "sessions"
  | "knowledge";

interface SettingsState {
  open: boolean;
  section: SettingsSection;
  openSettings: (section?: SettingsSection) => void;
  closeSettings: () => void;
  setSection: (section: SettingsSection) => void;
}

export const useSettingsStore = create<SettingsState>((set) => ({
  open: false,
  section: "general",
  openSettings: (section = "general") => set({ open: true, section }),
  closeSettings: () => set({ open: false }),
  setSection: (section) => set({ section }),
}));
