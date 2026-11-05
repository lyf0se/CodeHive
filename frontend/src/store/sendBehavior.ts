import { create } from "zustand";

export type SendBehavior = "queue" | "interject";

export const SEND_BEHAVIOR_KEY = "codehive-" + "send-behavior";

export const SEND_BEHAVIORS: {
  value: SendBehavior;
  labelKey: string;
  hintKey: string;
}[] = [
  { value: "queue", labelKey: "set.sendQueue", hintKey: "set.sendQueueHint" },
  {
    value: "interject",
    labelKey: "set.sendInterject",
    hintKey: "set.sendInterjectHint",
  },
];

function readBehavior(): SendBehavior {
  if (typeof window === "undefined") return "queue";
  try {
    return window.localStorage.getItem(SEND_BEHAVIOR_KEY) === "interject"
      ? "interject"
      : "queue";
  } catch {
    return "queue";
  }
}

interface SendBehaviorState {
  behavior: SendBehavior;
  setBehavior: (behavior: SendBehavior) => void;
}

/** 回答生成中，Enter/发送按钮默认执行的动作；另一个动作由 Ctrl+Enter 触发。 */
export const useSendBehavior = create<SendBehaviorState>((set) => ({
  behavior: readBehavior(),
  setBehavior: (behavior) => {
    try {
      window.localStorage.setItem(SEND_BEHAVIOR_KEY, behavior);
    } catch {
      /* private mode */
    }
    set({ behavior });
  },
}));
