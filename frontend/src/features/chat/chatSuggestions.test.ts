import { describe, expect, it } from "vitest";

import type { Conversation, GitChange, TestRun } from "@/lib/types";

import { buildChatSuggestions } from "./chatSuggestions";

const t = (key: string, vars?: Record<string, string | number>) =>
  vars ? `${key}:${JSON.stringify(vars)}` : key;

const change = (path: string): GitChange => ({ status: "M", path });
const testRun = (status: TestRun["status"], command = "pytest -q"): TestRun =>
  ({ status, command }) as TestRun;

describe("buildChatSuggestions", () => {
  it("prioritizes uncommitted changes, test files and the branch", () => {
    const items = buildChatSuggestions({
      changes: [change("frontend/src/app.ts"), change("backend/tests/test_api.py")],
      branch: "feat/tiered-memory",
      tests: [],
      workspaceName: "CodeHive",
      t,
    });

    expect(items.map((item) => item.id)).toEqual([
      "changes",
      "change-file",
      "branch",
    ]);
    expect(items[1].text).toContain("test_api.py");
    expect(items[2].text).toContain("feat/tiered-memory");
  });

  it("suggests diagnosing a failed test even without changes", () => {
    const items = buildChatSuggestions({
      changes: [],
      branch: "main",
      tests: [testRun("failed", "pytest tests/test_api.py")],
      workspaceName: "CodeHive",
      t,
    });

    expect(items[0].id).toBe("test-failed");
    expect(items[0].text).toContain("pytest tests/test_api.py");
    expect(items.some((item) => item.id === "branch")).toBe(false);
  });

  it("falls back to the last session and general questions", () => {
    const recent = { id: "conv-1", title: "订单流程" } as Conversation;
    const items = buildChatSuggestions({
      changes: [],
      branch: "main",
      tests: [],
      recent,
      workspaceName: "CodeHive",
      t,
    });

    expect(items.map((item) => item.id)).toEqual([
      "recent",
      "overview",
      "entry",
    ]);
    expect(items[0].conversationId).toBe("conv-1");
    expect(items[1].text).toContain("CodeHive");
  });

  it("returns three generic suggestions when nothing is known", () => {
    const items = buildChatSuggestions({
      changes: [],
      tests: [],
      workspaceName: "",
      t,
    });

    expect(items.map((item) => item.id)).toEqual([
      "overview",
      "entry",
      "flow",
    ]);
    expect(items[0].text).toContain("codebase");
  });
});
