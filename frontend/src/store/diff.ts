import { create } from "zustand";

export type DiffLayout = "split" | "inline";

export const DIFF_LAYOUT_KEY = "codehive-diff-layout";
export const DIFF_HIDE_KEY = "codehive-diff-hide-unchanged";

function readLayout(): DiffLayout {
  if (typeof window === "undefined") return "split";
  try {
    return window.localStorage.getItem(DIFF_LAYOUT_KEY) === "inline" ? "inline" : "split";
  } catch {
    return "split";
  }
}

function readHideUnchanged(): boolean {
  if (typeof window === "undefined") return true;
  try {
    return window.localStorage.getItem(DIFF_HIDE_KEY) !== "false";
  } catch {
    return true;
  }
}

interface DiffPreferences {
  layout: DiffLayout;
  hideUnchanged: boolean;
  setLayout: (layout: DiffLayout) => void;
  toggleHideUnchanged: () => void;
}

/** Diff 视图的并排/行内与“折叠未修改行”偏好，跨文件与刷新保留。 */
export const useDiffPreferences = create<DiffPreferences>((set, get) => ({
  layout: readLayout(),
  hideUnchanged: readHideUnchanged(),
  setLayout: (layout) => {
    try {
      window.localStorage.setItem(DIFF_LAYOUT_KEY, layout);
    } catch {
      /* private mode */
    }
    set({ layout });
  },
  toggleHideUnchanged: () => {
    const hideUnchanged = !get().hideUnchanged;
    try {
      window.localStorage.setItem(DIFF_HIDE_KEY, String(hideUnchanged));
    } catch {
      /* private mode */
    }
    set({ hideUnchanged });
  },
}));
