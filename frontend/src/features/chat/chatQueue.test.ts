import { beforeEach, describe, expect, it } from "vitest";

import {
  NEW_SESSION_KEY,
  QUEUE_STORAGE_KEY,
  queueKey,
  readQueues,
  writeQueues,
  type QueueMap,
} from "./chatQueue";

describe("chat queue storage", () => {
  beforeEach(() => {
    window.localStorage.clear();
  });

  it("persists and reads valid queued messages", () => {
    const value: QueueMap = {
      "ws-1:conv-1": [
        {
          id: "1",
          text: "hello",
          workspaceId: "ws-1",
          conversationId: "conv-1",
        },
      ],
    };

    writeQueues(value);

    expect(readQueues()).toEqual(value);
  });

  it("ignores malformed storage", () => {
    window.localStorage.setItem(QUEUE_STORAGE_KEY, "not json");
    expect(readQueues()).toEqual({});

    window.localStorage.setItem(
      QUEUE_STORAGE_KEY,
      JSON.stringify({ key: [{ text: "bad" }] }),
    );
    expect(readQueues()).toEqual({ key: [] });
  });

  it("builds distinct keys for sessions and workspaces", () => {
    expect(queueKey("ws-1", null)).toBe(`ws-1:${NEW_SESSION_KEY}`);
    expect(queueKey("ws-1", "conv-1")).toBe("ws-1:conv-1");
    expect(queueKey("ws-2", "conv-1")).toBe("ws-2:conv-1");
  });
});
