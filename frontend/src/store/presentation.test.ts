import { beforeEach, describe, expect, it } from "vitest";

import {
  applyPresentation,
  PRESENTATION_STORAGE_KEY,
  usePresentationStore,
} from "./presentation";

describe("presentation store", () => {
  beforeEach(() => {
    window.localStorage.clear();
    delete document.documentElement.dataset.presentation;
    usePresentationStore.setState({ enabled: false });
  });

  it("persists and applies the presentation flag", () => {
    usePresentationStore.getState().setEnabled(true);
    expect(window.localStorage.getItem(PRESENTATION_STORAGE_KEY)).toBe("true");
    expect(document.documentElement.dataset.presentation).toBe("true");

    usePresentationStore.getState().toggle();
    expect(window.localStorage.getItem(PRESENTATION_STORAGE_KEY)).toBe("false");
    expect(document.documentElement.dataset.presentation).toBeUndefined();
  });

  it("applies without storing when called directly", () => {
    applyPresentation(true);
    expect(document.documentElement.dataset.presentation).toBe("true");

    applyPresentation(false);
    expect(document.documentElement.dataset.presentation).toBeUndefined();
  });
});
