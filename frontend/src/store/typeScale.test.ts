import { beforeEach, describe, expect, it } from "vitest";

import {
  applyTypeScale,
  CODE_FONT_KEY,
  codeFontMetrics,
  TYPE_SCALE_KEY,
  useTypeScaleStore,
} from "./typeScale";

describe("type scale", () => {
  beforeEach(() => {
    window.localStorage.clear();
    delete document.documentElement.dataset.typeScale;
    useTypeScaleStore.setState({ scale: "compact", codeFontSize: null });
  });

  it("persists and applies a scale", () => {
    useTypeScaleStore.getState().setScale("standard");
    expect(window.localStorage.getItem(TYPE_SCALE_KEY)).toBe("standard");
    expect(document.documentElement.dataset.typeScale).toBe("standard");
  });

  it("applies a scale directly", () => {
    applyTypeScale("comfortable");
    expect(document.documentElement.dataset.typeScale).toBe("comfortable");
  });

  it("derives code font metrics from the scale unless overridden", () => {
    expect(codeFontMetrics("compact", null)).toEqual({ fontSize: 12, lineHeight: 20 });
    expect(codeFontMetrics("standard", null)).toEqual({ fontSize: 12.5, lineHeight: 21 });
    expect(codeFontMetrics("comfortable", 15)).toEqual({ fontSize: 15, lineHeight: 25 });
  });

  it("persists, clamps and clears a code font override", () => {
    useTypeScaleStore.getState().setCodeFontSize(14.2);

    expect(useTypeScaleStore.getState().codeFontSize).toBe(14);
    expect(window.localStorage.getItem(CODE_FONT_KEY)).toBe("14");

    useTypeScaleStore.getState().setCodeFontSize(99);
    expect(useTypeScaleStore.getState().codeFontSize).toBe(16);

    useTypeScaleStore.getState().setCodeFontSize(null);
    expect(useTypeScaleStore.getState().codeFontSize).toBeNull();
    expect(window.localStorage.getItem(CODE_FONT_KEY)).toBeNull();
  });
});
