import { beforeEach, describe, expect, it } from "vitest";

import { SEND_BEHAVIOR_KEY, useSendBehavior } from "./sendBehavior";

describe("send behavior", () => {
  beforeEach(() => {
    window.localStorage.clear();
    useSendBehavior.setState({ behavior: "queue" });
  });

  it("defaults to queue", () => {
    expect(useSendBehavior.getState().behavior).toBe("queue");
  });

  it("persists the preferred default action", () => {
    useSendBehavior.getState().setBehavior("interject");

    expect(useSendBehavior.getState().behavior).toBe("interject");
    expect(window.localStorage.getItem(SEND_BEHAVIOR_KEY)).toBe("interject");
  });
});
