import { create } from "zustand";

export const PRESENTATION_STORAGE_KEY = "codehive-presentation";

function readEnabled(): boolean {
  if (typeof window === "undefined") return false;
  try {
    return window.localStorage.getItem(PRESENTATION_STORAGE_KEY) === "true";
  } catch {
    // localStorage can be unavailable in hardened browser contexts.
    return false;
  }
}

/** Applies the presentation flag and lets Monaco / React Flow re-measure. */
export function applyPresentation(enabled: boolean) {
  if (typeof document === "undefined") return;
  const root = document.documentElement;
  if (enabled) root.dataset.presentation = "true";
  else delete root.dataset.presentation;
  window.dispatchEvent(new Event("resize"));
}

interface PresentationState {
  enabled: boolean;
  setEnabled: (enabled: boolean) => void;
  toggle: () => void;
}

const initialEnabled = readEnabled();

export const usePresentationStore = create<PresentationState>((set, get) => ({
  enabled: initialEnabled,
  setEnabled: (enabled) => {
    try {
      window.localStorage.setItem(PRESENTATION_STORAGE_KEY, String(enabled));
    } catch {
      // Ignore quota / privacy-mode failures; the in-memory choice still works.
    }
    applyPresentation(enabled);
    set({ enabled });
  },
  toggle: () => get().setEnabled(!get().enabled),
}));
