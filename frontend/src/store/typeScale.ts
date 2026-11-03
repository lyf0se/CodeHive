import { create } from "zustand";

export type TypeScale = "compact" | "standard" | "comfortable";

export const TYPE_SCALE_KEY = "codehive-type-scale";
export const CODE_FONT_KEY = "codehive-code-font-size";
export const CODE_FONT_MIN = 12;
export const CODE_FONT_MAX = 16;

export const TYPE_SCALES: {
  value: TypeScale;
  labelKey: string;
  hintKey: string;
}[] = [
  { value: "compact", labelKey: "typeScale.compact", hintKey: "typeScale.compactHint" },
  { value: "standard", labelKey: "typeScale.standard", hintKey: "typeScale.standardHint" },
  { value: "comfortable", labelKey: "typeScale.comfortable", hintKey: "typeScale.comfortableHint" },
];

function readScale(): TypeScale {
  if (typeof window === "undefined") return "compact";
  try {
    const value = window.localStorage.getItem(TYPE_SCALE_KEY);
    if (value === "compact" || value === "standard" || value === "comfortable") {
      return value;
    }
  } catch {
    /* private mode */
  }
  return "compact";
}

export function applyTypeScale(scale: TypeScale) {
  if (typeof document === "undefined") return;
  document.documentElement.dataset.typeScale = scale;
}

export function presetCodeFont(scale: TypeScale): number {
  if (scale === "compact") return 12;
  if (scale === "comfortable") return 13;
  return 12.5;
}

export function clampCodeFontSize(value: number): number {
  const stepped = Math.round(value * 2) / 2;
  return Math.min(CODE_FONT_MAX, Math.max(CODE_FONT_MIN, stepped));
}

export function codeFontMetrics(
  scale: TypeScale,
  override: number | null,
): { fontSize: number; lineHeight: number } {
  const fontSize = override ?? presetCodeFont(scale);
  return { fontSize, lineHeight: Math.round(fontSize * 1.68) };
}

function readCodeFontSize(): number | null {
  if (typeof window === "undefined") return null;
  try {
    const raw = window.localStorage.getItem(CODE_FONT_KEY);
    if (!raw) return null;
    const value = Number(raw);
    if (Number.isFinite(value)) return clampCodeFontSize(value);
  } catch {
    /* private mode */
  }
  return null;
}

interface TypeScaleState {
  scale: TypeScale;
  /** null 表示跟随界面字号档位。 */
  codeFontSize: number | null;
  setScale: (scale: TypeScale) => void;
  setCodeFontSize: (size: number | null) => void;
}

const initialScale = readScale();
const initialCodeFontSize = readCodeFontSize();

export const useTypeScaleStore = create<TypeScaleState>((set) => ({
  scale: initialScale,
  codeFontSize: initialCodeFontSize,
  setScale: (scale) => {
    try {
      window.localStorage.setItem(TYPE_SCALE_KEY, scale);
    } catch {
      /* private mode */
    }
    applyTypeScale(scale);
    set({ scale });
  },
  setCodeFontSize: (size) => {
    const next = size === null ? null : clampCodeFontSize(size);
    try {
      if (next === null) {
        window.localStorage.removeItem(CODE_FONT_KEY);
      } else {
        window.localStorage.setItem(CODE_FONT_KEY, String(next));
      }
    } catch {
      /* private mode */
    }
    set({ codeFontSize: next });
  },
}));

export function useCodeFontMetrics(): { fontSize: number; lineHeight: number } {
  const scale = useTypeScaleStore((state) => state.scale);
  const override = useTypeScaleStore((state) => state.codeFontSize);
  return codeFontMetrics(scale, override);
}
