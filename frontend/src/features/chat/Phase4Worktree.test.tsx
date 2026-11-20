import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { toast } from "sonner";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useLocaleStore } from "@/i18n";
import { en, zh } from "@/i18n/messages";
import { api, type ConversationWorktreeStatus } from "@/lib/api";
import { WorktreeBar } from "./WorktreeBar";

function makeInactiveStatus(): ConversationWorktreeStatus {
  return {
    active: false,
    kind: "workspace",
    root_path: "/repo/main",
    branch: "",
    base_commit: "",
    changed_files: [],
    diff: "",
    diff_truncated: false,
  };
}

function makeActiveStatus(
  overrides: Partial<ConversationWorktreeStatus> = {},
): ConversationWorktreeStatus {
  return {
    active: true,
    kind: "worktree",
    workspace_root: "/repo/main",
    root_path: "/tmp/codehive-worktrees/chat-1234",
    branch: "codehive/chat-1234",
    base_commit: "abc1234",
    changed_files: [
      { path: "src/app.py", status: "M", committed: true },
      { path: "src/new_helper.py", status: "?", committed: false },
    ],
    diff: [
      "diff --git a/src/app.py b/src/app.py",
      "--- a/src/app.py",
      "+++ b/src/app.py",
      "@@ -1 +1 @@",
      "-old_line()",
      "+new_line()",
    ].join("\n"),
    diff_truncated: false,
    created_at: 1732075200,
    ...overrides,
  };
}

beforeEach(() => {
  useLocaleStore.setState({ locale: "zh" });
  window.localStorage.clear();
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("Phase 4 · WorktreeBar 会话隔离控制栏", () => {
  it("未激活态渲染「开启 Worktree 隔离」按钮，点击后启用并触发 onStatusChanged", async () => {
    const user = userEvent.setup();
    const onStatusChanged = vi.fn();
    const enableSpy = vi
      .spyOn(api, "enableConversationWorktree")
      .mockResolvedValue(makeActiveStatus({ changed_files: [], diff: "" }));
    const toastSuccessSpy = vi.spyOn(toast, "success").mockImplementation(() => "1");

    render(
      <WorktreeBar
        workspaceId="ws-1"
        conversationId="conv-1"
        status={makeInactiveStatus()}
        onStatusChanged={onStatusChanged}
      />,
    );

    expect(screen.getByText("主工作区模式")).toBeInTheDocument();
    const enableBtn = screen.getByRole("button", { name: "开启 Worktree 隔离" });
    await user.click(enableBtn);

    await waitFor(() => {
      expect(enableSpy).toHaveBeenCalledWith("ws-1", "conv-1");
    });
    expect(toastSuccessSpy).toHaveBeenCalledWith("已开启会话 Worktree 隔离");
    expect(onStatusChanged).toHaveBeenCalledTimes(1);
  });

  it("disabled=true 时禁用「开启 Worktree 隔离」，且开启失败时以 role=alert 展示错误", async () => {
    const user = userEvent.setup();
    const onStatusChanged = vi.fn();
    const enableSpy = vi
      .spyOn(api, "enableConversationWorktree")
      .mockRejectedValue(new Error("当前工作区不是 git 仓库"));
    const toastErrorSpy = vi.spyOn(toast, "error").mockImplementation(() => "err");

    const { rerender } = render(
      <WorktreeBar
        workspaceId="ws-1"
        conversationId="conv-1"
        status={makeInactiveStatus()}
        disabled
        onStatusChanged={onStatusChanged}
      />,
    );

    const disabledBtn = screen.getByRole("button", { name: "开启 Worktree 隔离" });
    expect(disabledBtn).toBeDisabled();

    rerender(
      <WorktreeBar
        workspaceId="ws-1"
        conversationId="conv-1"
        status={makeInactiveStatus()}
        disabled={false}
        onStatusChanged={onStatusChanged}
      />,
    );

    await user.click(screen.getByRole("button", { name: "开启 Worktree 隔离" }));

    await waitFor(() => {
      expect(enableSpy).toHaveBeenCalledTimes(1);
    });
    expect(screen.getByRole("alert")).toHaveTextContent("当前工作区不是 git 仓库");
    expect(toastErrorSpy).toHaveBeenCalledWith("当前工作区不是 git 仓库");
    expect(onStatusChanged).not.toHaveBeenCalled();
  });

  it("激活态展示分支名与改动计数，支持展开/收起 Diff 与截断提示", async () => {
    const user = userEvent.setup();
    const activeStatus = makeActiveStatus({ diff_truncated: true });

    render(
      <WorktreeBar
        workspaceId="ws-1"
        conversationId="conv-1"
        status={activeStatus}
        onStatusChanged={vi.fn()}
      />,
    );

    const branchBadge = screen.getByText("codehive/chat-1234").closest("span");
    expect(branchBadge).toBeInTheDocument();
    expect(branchBadge?.parentElement).toHaveAttribute(
      "title",
      "/tmp/codehive-worktrees/chat-1234",
    );
    expect(screen.getByText("2 项改动")).toBeInTheDocument();

    // 默认收起 Diff 面板
    expect(screen.queryByTestId("worktree-diff-panel")).not.toBeInTheDocument();

    const toggleBtn = screen.getByRole("button", { name: "查看 Diff" });
    await user.click(toggleBtn);

    const diffPanel = screen.getByTestId("worktree-diff-panel");
    expect(diffPanel).toBeInTheDocument();
    expect(diffPanel).toHaveTextContent("src/app.py");
    expect(diffPanel).toHaveTextContent("src/new_helper.py");
    expect(diffPanel).toHaveTextContent("已提交");
    expect(diffPanel).toHaveTextContent("+new_line()");
    expect(diffPanel).toHaveTextContent("Diff 内容较长，已截断显示");

    // 再次点击可收起 Diff 预览
    await user.click(screen.getByRole("button", { name: "收起 Diff" }));
    expect(screen.queryByTestId("worktree-diff-panel")).not.toBeInTheDocument();
  });

  it("点击「合入主工作区」成功合入并通知刷新，遇冲突错误时以 role=alert 展示且保留控制栏", async () => {
    const user = userEvent.setup();
    const onStatusChanged = vi.fn();
    const mergeSpy = vi
      .spyOn(api, "mergeConversationWorktree")
      .mockResolvedValueOnce({
        merged: true,
        changed_files: ["src/app.py", "src/new_helper.py"],
        branch: "codehive/chat-1234",
        commit: "def5678",
        cleaned_up: true,
        message: "已将 Worktree 改动合入主工作区",
      })
      .mockResolvedValueOnce({
        merged: false,
        changed_files: [],
        branch: "codehive/chat-1234",
        cleaned_up: true,
        message: "Worktree 中无待合入改动",
      })
      .mockRejectedValueOnce(
        new Error("合入 Worktree 时与主工作区发生冲突，已安全回滚合并状态"),
      );
    const toastSuccessSpy = vi.spyOn(toast, "success").mockImplementation(() => "ok");
    const toastInfoSpy = vi.spyOn(toast, "info").mockImplementation(() => "info");
    const toastErrorSpy = vi.spyOn(toast, "error").mockImplementation(() => "err");

    render(
      <WorktreeBar
        workspaceId="ws-1"
        conversationId="conv-1"
        status={makeActiveStatus()}
        onStatusChanged={onStatusChanged}
      />,
    );

    // 1. 成功合入
    await user.click(screen.getByRole("button", { name: "合入主工作区" }));
    await waitFor(() => {
      expect(mergeSpy).toHaveBeenNthCalledWith(1, "ws-1", "conv-1");
    });
    expect(toastSuccessSpy).toHaveBeenCalledWith("已将 2 个文件合入主工作区");
    expect(onStatusChanged).toHaveBeenCalledTimes(1);

    // 2. 无待合入改动
    await user.click(screen.getByRole("button", { name: "合入主工作区" }));
    await waitFor(() => {
      expect(mergeSpy).toHaveBeenNthCalledWith(2, "ws-1", "conv-1");
    });
    expect(toastInfoSpy).toHaveBeenCalledWith("当前 Worktree 无待合入改动");
    expect(onStatusChanged).toHaveBeenCalledTimes(2);

    // 3. 冲突报错：展示 role=alert、建议文案，并保持组件稳定可用
    await user.click(screen.getByRole("button", { name: "合入主工作区" }));
    await waitFor(() => {
      expect(mergeSpy).toHaveBeenNthCalledWith(3, "ws-1", "conv-1");
    });
    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent(
      "合入 Worktree 时与主工作区发生冲突，已安全回滚合并状态",
    );
    expect(alert).toHaveTextContent("已保留当前 Worktree 与改动");
    expect(toastErrorSpy).toHaveBeenCalledWith(
      "合入 Worktree 时与主工作区发生冲突，已安全回滚合并状态",
    );
    expect(screen.getByRole("button", { name: "丢弃隔离" })).toBeInTheDocument();
  });

  it("点击「丢弃隔离」调用 discardConversationWorktree 并触发刷新回调", async () => {
    const user = userEvent.setup();
    const onStatusChanged = vi.fn();
    const discardSpy = vi
      .spyOn(api, "discardConversationWorktree")
      .mockResolvedValue({
        discarded: true,
        branch: "codehive/chat-1234",
        worktree_path: "/tmp/codehive-worktrees/chat-1234",
        message: "已丢弃并清理会话 Worktree",
      });
    const toastSuccessSpy = vi.spyOn(toast, "success").mockImplementation(() => "ok");

    render(
      <WorktreeBar
        workspaceId="ws-1"
        conversationId="conv-1"
        status={makeActiveStatus()}
        onStatusChanged={onStatusChanged}
      />,
    );

    await user.click(screen.getByRole("button", { name: "丢弃隔离" }));

    await waitFor(() => {
      expect(discardSpy).toHaveBeenCalledWith("ws-1", "conv-1");
    });
    expect(toastSuccessSpy).toHaveBeenCalledWith("已丢弃并清理会话 Worktree");
    expect(onStatusChanged).toHaveBeenCalledTimes(1);
  });

  it("英文 locale 下全部文案正常切换且无 fallback 键名泄漏，中英文 key 完全一致", async () => {
    const zhWorktreeKeys = Object.keys(zh).filter((k) => k.startsWith("chat.worktree")).sort();
    const enWorktreeKeys = Object.keys(en).filter((k) => k.startsWith("chat.worktree")).sort();
    expect(enWorktreeKeys).toEqual(zhWorktreeKeys);
    expect(zhWorktreeKeys.length).toBeGreaterThan(0);

    useLocaleStore.setState({ locale: "en" });
    const user = userEvent.setup();

    const { rerender } = render(
      <WorktreeBar
        workspaceId="ws-1"
        conversationId="conv-1"
        status={makeInactiveStatus()}
        onStatusChanged={vi.fn()}
      />,
    );

    expect(screen.getByText("Main workspace mode")).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Enable Worktree Isolation" }),
    ).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/chat\.worktree/);

    rerender(
      <WorktreeBar
        workspaceId="ws-1"
        conversationId="conv-1"
        status={makeActiveStatus({ diff_truncated: true })}
        onStatusChanged={vi.fn()}
      />,
    );

    expect(screen.getByText("Worktree Isolated")).toBeInTheDocument();
    expect(screen.getByText("2 changed")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "View Diff" }));
    expect(screen.getByText("Changed files in worktree")).toBeInTheDocument();
    expect(screen.getByText(/committed/)).toBeInTheDocument();
    expect(
      screen.getByText("Diff output is truncated due to size limit"),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Merge to Main" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Discard" })).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/chat\.worktree/);
  });

  it("api.ts 会话 Worktree 方法构造正确的 HTTP 路由、查询参数与请求体", async () => {
    const fetchSpy = vi
      .spyOn(globalThis, "fetch")
      .mockImplementation(async () => new Response(JSON.stringify({ ok: true }), { status: 200 }));

    await api.getConversationWorktree("ws-1", "conv-1", false);
    expect(fetchSpy).toHaveBeenLastCalledWith(
      "/api/workspaces/ws-1/conversations/conv-1/worktree?include_diff=false",
      expect.objectContaining({
        headers: expect.objectContaining({ "Content-Type": "application/json" }),
      }),
    );

    await api.enableConversationWorktree("ws-1", "conv-1", {
      name: "feat-x",
      base: "main",
    });
    expect(fetchSpy).toHaveBeenLastCalledWith(
      "/api/workspaces/ws-1/conversations/conv-1/worktree",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ name: "feat-x", base: "main" }),
      }),
    );

    await api.mergeConversationWorktree("ws-1", "conv-1", { cleanup: false });
    expect(fetchSpy).toHaveBeenLastCalledWith(
      "/api/workspaces/ws-1/conversations/conv-1/worktree/merge",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ cleanup: false }),
      }),
    );

    await api.discardConversationWorktree("ws-1", "conv-1", true);
    expect(fetchSpy).toHaveBeenLastCalledWith(
      "/api/workspaces/ws-1/conversations/conv-1/worktree?force=true",
      expect.objectContaining({
        method: "DELETE",
      }),
    );
  });
});
