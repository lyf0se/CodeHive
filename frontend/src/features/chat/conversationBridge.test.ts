import { describe, expect, it } from "vitest";

import {
  consumePendingConversation,
  requestConversation,
} from "./conversationBridge";

describe("conversationBridge", () => {
  it("stores a pending conversation and consumes it once", () => {
    requestConversation("ws-1", "conversation-1");

    expect(consumePendingConversation("ws-2")).toBeNull();
    expect(consumePendingConversation("ws-1")).toBe("conversation-1");
    expect(consumePendingConversation("ws-1")).toBeNull();
  });
});
