import { beforeEach, describe, expect, it } from "vitest";

import {
  DIFF_HIDE_KEY,
  DIFF_LAYOUT_KEY,
  useDiffPreferences,
} from "./diff";

describe("diff preferences", () => {
  beforeEach(() => {
    window.localStorage.clear();
    useDiffPreferences.setState({ layout: "split", hideUnchanged: true });
  });

  it("persists the layout choice", () => {
    useDiffPreferences.getState().setLayout("inline");
    expect(window.localStorage.getItem(DIFF_LAYOUT_KEY)).toBe("inline");
    expect(useDiffPreferences.getState().layout).toBe("inline");
  });

  it("persists the hide-unchanged toggle", () => {
    useDiffPreferences.getState().toggleHideUnchanged();
    expect(window.localStorage.getItem(DIFF_HIDE_KEY)).toBe("false");
    expect(useDiffPreferences.getState().hideUnchanged).toBe(false);
  });
});
