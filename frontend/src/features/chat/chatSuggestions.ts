import type { Conversation, GitChange, TestRun } from "@/lib/types";

export type SuggestionIcon =
  | "changes"
  | "file"
  | "test"
  | "branch"
  | "recent"
  | "overview"
  | "entry"
  | "flow";

export interface ChatSuggestion {
  id: string;
  text: string;
  icon: SuggestionIcon;
  conversationId?: string;
}

type Translate = (key: string, vars?: Record<string, string | number>) => string;

/**
 * 根据工作区当前状态挑选首页推荐问题：优先未提交改动、失败测试、非主干分支，
 * 其次最近的会话；都没有时才回退到通用问题。
 */
export function buildChatSuggestions({
  changes,
  branch,
  tests,
  recent,
  workspaceName,
  t,
}: {
  changes: GitChange[];
  branch?: string;
  tests: TestRun[];
  recent?: Conversation;
  workspaceName?: string;
  t: Translate;
}): ChatSuggestion[] {
  const candidates: ChatSuggestion[] = [];
  const defaultBranch =
    !branch || branch === "main" || branch === "master" || branch === "HEAD";

  if (changes.length) {
    candidates.push({
      id: "changes",
      icon: "changes",
      text: t("chat.suggestChanges", { count: changes.length }),
    });
  }

  const failed = tests.find((test) =>
    ["failed", "error", "timeout"].includes(test.status),
  );
  if (failed) {
    candidates.push({
      id: "test-failed",
      icon: "test",
      text: t("chat.suggestFailedTest", {
        command: failed.command || t("nav.tests"),
      }),
    });
  } else if (tests.some((test) => test.status === "running" || test.status === "queued")) {
    candidates.push({
      id: "test-running",
      icon: "test",
      text: t("chat.suggestRunningTest"),
    });
  }

  if (changes.length) {
    const first =
      changes.find((change) => /(^|\/)(tests?|specs?)\//i.test(change.path)) ??
      changes[0];
    const file = first.path.split("/").pop() || first.path;
    candidates.push({
      id: "change-file",
      icon: "file",
      text: t("chat.suggestChangeFile", { file }),
    });
  }

  if (!defaultBranch && branch) {
    candidates.push({
      id: "branch",
      icon: "branch",
      text: t("chat.suggestBranch", { branch }),
    });
  }

  if (recent) {
    candidates.push({
      id: "recent",
      icon: "recent",
      text: t("chat.suggestRecent", { title: recent.title }),
      conversationId: recent.id,
    });
  }

  candidates.push(
    {
      id: "overview",
      icon: "overview",
      text: t("chat.suggestOverview", { name: workspaceName || "codebase" }),
    },
    {
      id: "entry",
      icon: "entry",
      text: t("chat.suggestEntry"),
    },
    {
      id: "flow",
      icon: "flow",
      text: t("chat.suggestFlow"),
    },
  );

  const seen = new Set<string>();
  return candidates.filter((item) => {
    if (seen.has(item.id) || !item.text.trim()) return false;
    seen.add(item.id);
    return true;
  }).slice(0, 3);
}
