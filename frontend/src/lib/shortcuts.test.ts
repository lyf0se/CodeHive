import { beforeEach, describe, expect, it } from "vitest";

import {
  SHORTCUT_COMMANDS,
  comboFromEvent,
  conflictOf,
  defaultBindings,
  formatCombo,
  loadBindings,
  matchShortcut,
  resetBindings,
  saveBindings,
} from "./shortcuts";

function key(combo: Record<string, unknown>): KeyboardEvent {
  return {
    ctrlKey: false,
    metaKey: false,
    altKey: false,
    shiftKey: false,
    repeat: false,
    ...combo,
  } as unknown as KeyboardEvent;
}

describe("shortcuts", () => {
  beforeEach(() => {
    window.localStorage.clear();
  });

  it("normalizes a keyboard event into a combination", () => {
    expect(comboFromEvent(key({ ctrlKey: true, key: "k" }))).toBe("Ctrl+K");
    expect(comboFromEvent(key({ metaKey: true, shiftKey: true, key: "p" }))).toBe("Ctrl+Shift+P");
    expect(comboFromEvent(key({ key: "Control" }))).toBe("");
  });

  it("matches bindings regardless of modifier order", () => {
    const bindings = { ...defaultBindings(), search: "Ctrl+Shift+K" };
    expect(matchShortcut(key({ ctrlKey: true, shiftKey: true, key: "k" }), bindings)).toBe("search");
    expect(matchShortcut(key({ ctrlKey: true, key: "k" }), bindings)).toBeNull();
    expect(matchShortcut(key({ ctrlKey: true, key: "k", repeat: true }), bindings)).toBeNull();
  });

  it("reports conflicts with another command", () => {
    const bindings = defaultBindings();
    expect(conflictOf("search", "Ctrl+B", bindings)).toBe("toggleSidebar");
    expect(conflictOf("search", "Ctrl+Shift+Z", bindings)).toBeNull();
  });

  it("persists custom bindings and restores defaults", () => {
    const custom = { ...defaultBindings(), toggleSidebar: "Ctrl+Alt+B" };
    saveBindings(custom);
    expect(loadBindings().toggleSidebar).toBe("Ctrl+Alt+B");

    const restored = resetBindings();
    expect(restored.toggleSidebar).toBe("Ctrl+B");
    expect(loadBindings().toggleSidebar).toBe("Ctrl+B");
  });

  it("ignores unknown or malformed stored bindings", () => {
    window.localStorage.setItem("codehive-shortcuts", "{oops");
    expect(loadBindings()).toEqual(defaultBindings());
    window.localStorage.setItem("codehive-shortcuts", JSON.stringify({ ghost: "Ctrl+Q" }));
    expect(loadBindings()).toEqual(defaultBindings());
  });

  it("formats combinations for display", () => {
    expect(formatCombo("Ctrl+Alt+P")).toBe("Ctrl + Alt + P");
    expect(formatCombo("")).toBe("");
  });

  it("every command has a unique default binding", () => {
    const seen = new Set<string>();
    for (const command of SHORTCUT_COMMANDS) {
      expect(seen.has(command.defaults)).toBe(false);
      seen.add(command.defaults);
    }
  });
});
