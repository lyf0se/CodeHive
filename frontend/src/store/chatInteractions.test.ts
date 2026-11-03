import { beforeEach, describe, expect, it } from "vitest";

import {
  CHAT_INTERACTIONS_KEY,
  interactionsFor,
  useChatInteractions,
} from "./chatInteractions";

const base = {
  id: "int-1",
  workspaceId: "ws-1",
  conversationId: "conv-1",
  kind: "question" as const,
  question: "Which file?",
  options: ["a.py", "b.py"],
  answer: "a.py",
};

describe("chat interactions", () => {
  beforeEach(() => {
    window.localStorage.clear();
    useChatInteractions.setState({ records: [] });
  });

  it("stores a record, persists it, and filters by conversation", () => {
    useChatInteractions.getState().add(base);

    expect(
      interactionsFor(useChatInteractions.getState().records, "ws-1", "conv-1"),
    ).toHaveLength(1);
    expect(
      interactionsFor(useChatInteractions.getState().records, "ws-1", "conv-2"),
    ).toHaveLength(0);
    expect(
      JSON.parse(window.localStorage.getItem(CHAT_INTERACTIONS_KEY) ?? "[]"),
    ).toHaveLength(1);
  });

  it("replaces the same interaction id", () => {
    useChatInteractions.getState().add(base);
    useChatInteractions.getState().add({ ...base, answer: "b.py" });

    const records = useChatInteractions.getState().records;
    expect(records).toHaveLength(1);
    expect(records[0].answer).toBe("b.py");
  });
});
