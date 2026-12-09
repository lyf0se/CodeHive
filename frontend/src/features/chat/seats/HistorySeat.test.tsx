import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useLocaleStore } from "@/i18n";
import type { Conversation } from "@/lib/types";

import { HistorySeat } from "./HistorySeat";

beforeEach(() => {
  useLocaleStore.setState({ locale: "zh" });
});

const conversations: Conversation[] = [
  {
    id: "c1",
    title: "登录修复",
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-02T00:00:00Z",
  },
];

describe("HistorySeat", () => {
  it("渲染会话列表，搜索 / 切换 / 归档 / 加载更多全部走 props 回调", async () => {
    const user = userEvent.setup();
    const onQueryChange = vi.fn();
    const onSwitchTab = vi.fn();
    const onArchive = vi.fn();
    const onDelete = vi.fn();
    const onLoadMore = vi.fn();
    render(
      <HistorySeat
        query=""
        onQueryChange={onQueryChange}
        conversations={conversations}
        conversationId={null}
        onSwitchTab={onSwitchTab}
        onRename={vi.fn()}
        onArchive={onArchive}
        onDelete={onDelete}
        archivePending={false}
        canLoadMore
        onLoadMore={onLoadMore}
      />,
    );

    expect(screen.getByText("登录修复")).toBeInTheDocument();

    await user.type(screen.getByPlaceholderText("搜索会话…"), "修");
    expect(onQueryChange).toHaveBeenLastCalledWith("修");

    await user.click(screen.getByText("登录修复"));
    expect(onSwitchTab).toHaveBeenCalledWith("c1");

    await user.click(screen.getByRole("button", { name: "归档" }));
    expect(onArchive).toHaveBeenCalledWith("c1");

    await user.click(screen.getByRole("button", { name: "永久删除" }));
    expect(onDelete).toHaveBeenCalledWith(conversations[0]);

    await user.click(screen.getByText("加载更多"));
    expect(onLoadMore).toHaveBeenCalledTimes(1);
  });

  it("空列表渲染空态文案", () => {
    render(
      <HistorySeat
        query=""
        onQueryChange={vi.fn()}
        conversations={[]}
        conversationId={null}
        onSwitchTab={vi.fn()}
        onRename={vi.fn()}
        onArchive={vi.fn()}
        archivePending={false}
        canLoadMore={false}
        onLoadMore={vi.fn()}
      />,
    );
    expect(screen.getByText("还没有历史会话")).toBeInTheDocument();
  });
});
