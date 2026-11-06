import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useLocaleStore } from "@/i18n";
import type { Conversation } from "@/lib/types";

import { SessionTabsSeat } from "./SessionTabsSeat";

beforeEach(() => {
  useLocaleStore.setState({ locale: "zh" });
});

const conversation = (id: string, title: string, updated_at: string): Conversation => ({
  id,
  title,
  created_at: "2026-01-01T00:00:00Z",
  updated_at,
});

describe("SessionTabsSeat", () => {
  it("渲染标签页，切换 / 关闭 / 新建全部走 props 回调", async () => {
    const user = userEvent.setup();
    const onSwitchTab = vi.fn();
    const onCloseTab = vi.fn();
    const onNewSession = vi.fn();
    render(
      <SessionTabsSeat
        tabs={[
          { id: "c1", title: "会话一" },
          { id: "c2", title: "会话二" },
        ]}
        conversationById={new Map([
          ["c1", conversation("c1", "会话一", "2026-01-02T00:00:00Z")],
          ["c2", conversation("c2", "会话二", "2026-01-03T00:00:00Z")],
        ])}
        readMap={{ c2: "2026-01-03T00:00:00Z" }}
        conversationId="c1"
        pending={false}
        onSwitchTab={onSwitchTab}
        onCloseTab={onCloseTab}
        onNewSession={onNewSession}
      />,
    );

    await user.click(screen.getByText("会话二"));
    expect(onSwitchTab).toHaveBeenCalledWith("c2");

    await user.click(screen.getAllByRole("button", { name: "关闭标签" })[0]);
    expect(onCloseTab).toHaveBeenCalledWith("c1");

    await user.click(screen.getByRole("button", { name: "新会话" }));
    expect(onNewSession).toHaveBeenCalledTimes(1);
  });

  it("已读位点一致时后台标签不显示未读点", () => {
    const { container } = render(
      <SessionTabsSeat
        tabs={[{ id: "c1", title: "会话一" }]}
        conversationById={
          new Map([["c1", conversation("c1", "会话一", "2026-01-02T00:00:00Z")]])
        }
        readMap={{ c1: "2026-01-02T00:00:00Z" }}
        conversationId={null}
        pending={false}
        onSwitchTab={vi.fn()}
        onCloseTab={vi.fn()}
        onNewSession={vi.fn()}
      />,
    );
    expect(container.querySelector(".bg-accent.rounded-full")).toBeNull();
  });
});
