import { describe, expect, it } from "vitest";

import { cn, languageForPath, languageLabel, shortPath } from "./utils";

describe("languageForPath", () => {
  it("maps common extensions to Monaco languages", () => {
    expect(languageForPath("backend/app/main.py")).toBe("python");
    expect(languageForPath("src/App.tsx")).toBe("typescript");
    expect(languageForPath("README.md")).toBe("markdown");
    expect(languageForPath("conf/settings.yml")).toBe("yaml");
  });

  it("returns null for unknown or missing extensions", () => {
    expect(languageForPath("Makefile")).toBeNull();
    expect(languageForPath("data.unknownext")).toBeNull();
    expect(languageForPath(null)).toBeNull();
  });
});

describe("languageLabel", () => {
  it("capitalises the two first-class languages", () => {
    expect(languageLabel("python")).toBe("Python");
    expect(languageLabel("java")).toBe("Java");
    expect(languageLabel(null)).toBe("Text");
  });
});

describe("shortPath", () => {
  it("keeps short paths and elides deep ones", () => {
    expect(shortPath("app.py")).toBe("app.py");
    expect(shortPath("a/b/c/d/e.tsx", 8)).toBe("a/…/d/e.tsx");
  });
});

describe("cn", () => {
  it("keeps semantic font sizes when a text color is present", () => {
    expect(cn("text-micro text-slate-400")).toBe("text-micro text-slate-400");
    expect(cn("text-meta", "text-rose")).toBe("text-meta text-rose");
  });

  it("still lets a later semantic size override an earlier one", () => {
    expect(cn("text-micro", "text-ui")).toBe("text-ui");
  });
});
