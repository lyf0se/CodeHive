import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { toast } from "sonner";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useLocaleStore } from "@/i18n";
import { api, ApiError, type ConversationTreeNode } from "@/lib/api";

import {
  ConversationTreePanel,
  buildConversationTreeRows,
  resolveEffectiveActiveId,
} from "./ConversationTreePanel";

function makeNodes(): ConversationTreeNode[] {
  return [
    {
      id: "root",
      parent_id: null,
      kind: "branch_summary",
      role: null,
      preview: "根节点问题",
      created_at: 1,
    },
    {
      id: "a1",
      parent_id: "root",
      kind: "message",
      role: "assistant",
      preview: "第一个回答",
      created_at: 2,
    },
    {
      id: "a2",
      parent_id: "root",
      kind: "message",
      role: "user",
      preview: "第二个回答",
      created_at: 3,
    },
    {
      id: "deep",
      parent_id: "a1",
      kind: "compaction",
      role: null,
      preview: "深层摘要",
      created_at: 4,
    },
  ];
}

function renderPanel(
  overrides: {
    disabled?: boolean;
    onSwitched?: (id: string) => void;
    onClose?: () => void;
    isSessionCurrent?: () => boolean;
    onSwitchPendingChange?: (pending: boolean) => void;
  } = {},
) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const onSwitched = overrides.onSwitched ?? vi.fn();
  const onClose = overrides.onClose ?? vi.fn();
  const tree = (props: {
    disabled: boolean;
    workspaceId: string;
    conversationId: string;
  }) => (
    <QueryClientProvider client={client}>
      <ConversationTreePanel
        workspaceId={props.workspaceId}
        conversationId={props.conversationId}
        open
        disabled={props.disabled}
        isSessionCurrent={overrides.isSessionCurrent}
        onSwitchPendingChange={overrides.onSwitchPendingChange}
        onClose={onClose}
        onSwitched={onSwitched}
      />
    </QueryClientProvider>
  );
  const view = render(
    tree({
      disabled: overrides.disabled ?? false,
      workspaceId: "ws-1",
      conversationId: "conv-1",
    }),
  );
  return {
    ...view,
    client,
    onSwitched,
    onClose,
    // 复用同一 QueryClient，模拟会话在确认框打开后进入生成态。
    rerenderDisabled: (disabled: boolean) =>
      view.rerender(tree({ disabled, workspaceId: "ws-1", conversationId: "conv-1" })),
    // 复用同一实例切换会话，模拟迟到回调发生时父组件已换会话。
    rerenderSession: (workspaceId: string, conversationId: string) =>
      view.rerender(tree({ disabled: false, workspaceId, conversationId })),
  };
}

beforeEach(() => {
  useLocaleStore.setState({ locale: "zh" });
});

/** 手动控制的 Promise，用于制造“切换请求在途”的时间窗。 */
function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((res) => {
    resolve = res;
  });
  return { promise, resolve };
}

describe("buildConversationTreeRows", () => {
  it("按 parent_id 还原先序树：线性连续不缩进，仅分叉点递增缩进层级", () => {
    const rows = buildConversationTreeRows(makeNodes());
    expect(rows.map((row) => [row.node.id, row.depth])).toEqual([
      ["root", 0],
      ["a1", 1],
      ["deep", 1],
      ["a2", 1],
    ]);
  });

  it("过滤内部噪音节点与纯工具调用步，重连后代并解析最近可见活跃祖先", () => {
    const raw: ConversationTreeNode[] = [
      { id: "u1", parent_id: null, kind: "message", role: "user", preview: "用户提问", created_at: 1 },
      { id: "mc", parent_id: "u1", kind: "model_change", role: null, preview: "m4", created_at: 2 },
      { id: "tc", parent_id: "mc", kind: "thinking_level_change", role: null, preview: "high", created_at: 3 },
      { id: "draft", parent_id: "tc", kind: "custom", role: null, preview: "db_draft_link", created_at: 4 },
      {
        id: "a_tool",
        parent_id: "draft",
        kind: "message",
        role: "assistant",
        preview: "read_file",
        created_at: 5,
        is_tool_turn: true,
      },
      { id: "tr", parent_id: "a_tool", kind: "message", role: "tool_result", preview: "", created_at: 6 },
      {
        id: "a_final",
        parent_id: "tr",
        kind: "message",
        role: "assistant",
        preview: "最终总结",
        created_at: 7,
        is_tool_turn: false,
      },
      { id: "link", parent_id: "a_final", kind: "custom", role: null, preview: "db_message_link", created_at: 8 },
    ];
    const rows = buildConversationTreeRows(raw);
    expect(rows.map((r) => [r.node.id, r.depth])).toEqual([
      ["u1", 0],
      ["a_final", 0],
    ]);
    expect(resolveEffectiveActiveId(raw, "link")).toBe("a_final");
    expect(resolveEffectiveActiveId(raw, "tr")).toBe("u1");
  });

  it("父节点缺失的孤儿节点提升为根，不丢节点", () => {
    const rows = buildConversationTreeRows([
      {
        id: "lost",
        parent_id: "missing",
        kind: "message",
        role: "user",
        preview: "孤儿",
        created_at: 2,
      },
    ]);
    expect(rows).toHaveLength(1);
    expect(rows[0]).toMatchObject({ depth: 0 });
  });
});

describe("ConversationTreePanel", () => {
  it("渲染净化后的树形分叉缩进、中文角色标签与截断预览，并高亮活动节点", async () => {
    vi.spyOn(api, "getConversationTree").mockResolvedValue({
      active_entry_id: "a1",
      nodes: makeNodes(),
    });

    renderPanel();

    const items = await screen.findAllByRole("treeitem");
    expect(items.map((item) => item.getAttribute("data-depth"))).toEqual([
      "0",
      "1",
      "1",
      "1",
    ]);
    // 分叉节点缩进通过按钮 padding-left 递增体现。
    expect(
      Number.parseInt(
        items[1].querySelector("button")?.style.paddingLeft ?? "0",
        10,
      ),
    ).toBeGreaterThan(
      Number.parseInt(
        items[0].querySelector("button")?.style.paddingLeft ?? "0",
        10,
      ),
    );

    expect(screen.getByText("根节点问题")).toBeInTheDocument();
    expect(screen.getByText("深层摘要")).toBeInTheDocument();
    expect(screen.getByText("分支摘要")).toBeInTheDocument();
    expect(screen.getByText("压缩")).toBeInTheDocument();
    expect(screen.getByText("助手")).toBeInTheDocument();
    expect(screen.getByText("用户")).toBeInTheDocument();

    const active = items.find(
      (item) => item.getAttribute("data-active") === "true",
    );
    expect(active).toBeTruthy();
    expect(active).toHaveAttribute("aria-selected", "true");
    expect(active?.textContent).toContain("第一个回答");
  });

  it("空树给出明确提示", async () => {
    vi.spyOn(api, "getConversationTree").mockResolvedValue({
      active_entry_id: null,
      nodes: [],
    });

    renderPanel();

    expect(
      await screen.findByText("这个会话还没有可导航的节点"),
    ).toBeInTheDocument();
  });

  it("加载失败展示错误与重试入口", async () => {
    vi.spyOn(api, "getConversationTree").mockRejectedValue(
      new Error("boom"),
    );

    renderPanel();

    expect(
      await screen.findByText("加载会话树失败：boom"),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "重试" })).toBeInTheDocument();
  });

  it("点击节点弹确认框，默认不生成摘要并调用切换接口", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "getConversationTree").mockResolvedValue({
      active_entry_id: "root",
      nodes: makeNodes(),
    });
    const switchSpy = vi
      .spyOn(api, "switchConversationBranch")
      .mockResolvedValue({
        conversation_id: "conv-1",
        entry_id: "a2",
        summary_added: false,
      });
    const toastSpy = vi.spyOn(toast, "success").mockImplementation(() => "1");
    const { onSwitched } = renderPanel();

    await user.click(await screen.findByText("第二个回答"));
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    const checkbox = screen.getByRole("checkbox", {
      name: /切换时生成分支摘要/,
    });
    expect(checkbox).not.toBeChecked();

    await user.click(screen.getByRole("button", { name: "切换分支" }));

    await waitFor(() => {
      expect(switchSpy).toHaveBeenCalledWith("ws-1", "conv-1", "a2", false);
    });
    expect(toastSpy).toHaveBeenCalledWith("已切换到该分支");
    // 成功后复用 openConversation 的刷新入口。
    expect(onSwitched).toHaveBeenCalledWith("conv-1");
  });

  it("勾选摘要开关后以 summary=true 切换并提示已生成摘要", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "getConversationTree").mockResolvedValue({
      active_entry_id: "root",
      nodes: makeNodes(),
    });
    const switchSpy = vi
      .spyOn(api, "switchConversationBranch")
      .mockResolvedValue({
        conversation_id: "conv-2",
        entry_id: "a2",
        summary_added: true,
      });
    const toastSpy = vi.spyOn(toast, "success").mockImplementation(() => "1");
    const { onSwitched } = renderPanel();

    await user.click(await screen.findByText("第二个回答"));
    await user.click(
      screen.getByRole("checkbox", { name: /切换时生成分支摘要/ }),
    );
    await user.click(screen.getByRole("button", { name: "切换分支" }));

    await waitFor(() => {
      expect(switchSpy).toHaveBeenCalledWith("ws-1", "conv-1", "a2", true);
    });
    expect(toastSpy).toHaveBeenCalledWith("已切换分支并生成摘要");
    expect(onSwitched).toHaveBeenCalledWith("conv-2");
  });

  it("切换遇到 409 时展示冲突提示且不刷新会话", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "getConversationTree").mockResolvedValue({
      active_entry_id: "root",
      nodes: makeNodes(),
    });
    vi.spyOn(api, "switchConversationBranch").mockRejectedValue(
      new ApiError(409, "conflict", "entry changed"),
    );
    const toastSpy = vi.spyOn(toast, "error").mockImplementation(() => "1");
    const { onSwitched } = renderPanel();

    await user.click(await screen.findByText("第二个回答"));
    await user.click(screen.getByRole("button", { name: "切换分支" }));

    expect(
      await screen.findByText("会话状态已变化，请刷新后重试"),
    ).toBeInTheDocument();
    expect(screen.getByRole("alert")).toBeInTheDocument();
    expect(toastSpy).toHaveBeenCalledWith("会话状态已变化，请刷新后重试");
    expect(onSwitched).not.toHaveBeenCalled();
  });

  it("切换遇到 404 时展示节点不存在提示", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "getConversationTree").mockResolvedValue({
      active_entry_id: "root",
      nodes: makeNodes(),
    });
    vi.spyOn(api, "switchConversationBranch").mockRejectedValue(
      new ApiError(404, "not_found", "entry missing"),
    );
    vi.spyOn(toast, "error").mockImplementation(() => "1");
    renderPanel();

    await user.click(await screen.findByText("第二个回答"));
    await user.click(screen.getByRole("button", { name: "切换分支" }));

    expect(
      await screen.findByText("该分支节点已不存在，请刷新后重试"),
    ).toBeInTheDocument();
  });

  it("会话生成中禁用节点切换", async () => {
    vi.spyOn(api, "getConversationTree").mockResolvedValue({
      active_entry_id: "root",
      nodes: makeNodes(),
    });

    renderPanel({ disabled: true });

    const node = await screen.findByRole("button", { name: /第二个回答/ });
    expect(node).toBeDisabled();
  });

  it("确认框打开后会话进入生成态时禁用确认按钮", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "getConversationTree").mockResolvedValue({
      active_entry_id: "root",
      nodes: makeNodes(),
    });
    const { rerenderDisabled } = renderPanel();

    await user.click(await screen.findByText("第二个回答"));
    expect(screen.getByRole("button", { name: "切换分支" })).toBeEnabled();

    rerenderDisabled(true);

    expect(screen.getByRole("button", { name: "切换分支" })).toBeDisabled();
  });

  it("切换请求在途时切换会话，迟到的成功回调不再跳回旧会话", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "getConversationTree").mockResolvedValue({
      active_entry_id: "root",
      nodes: makeNodes(),
    });
    const gate = deferred<{
      conversation_id: string;
      entry_id: string;
      summary_added: boolean;
    }>();
    vi.spyOn(api, "switchConversationBranch").mockImplementation(
      () => gate.promise,
    );
    const toastSpy = vi.spyOn(toast, "success").mockImplementation(() => "1");
    const { onSwitched, rerenderSession } = renderPanel();

    await user.click(await screen.findByText("第二个回答"));
    await user.click(screen.getByRole("button", { name: "切换分支" }));
    await waitFor(() => {
      expect(api.switchConversationBranch).toHaveBeenCalledTimes(1);
    });

    // 请求未返回时父组件已切到另一个会话。
    rerenderSession("ws-1", "conv-2");
    await act(async () => {
      gate.resolve({
        conversation_id: "conv-1",
        entry_id: "a2",
        summary_added: false,
      });
      await gate.promise;
    });

    // 迟到的成功回调必须被丢弃，不能把用户拉回 conv-1。
    expect(onSwitched).not.toHaveBeenCalled();
    expect(toastSpy).not.toHaveBeenCalled();
  });

  it("父组件判定会话已失效时，成功回调不刷新也不提示", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "getConversationTree").mockResolvedValue({
      active_entry_id: "root",
      nodes: makeNodes(),
    });
    const gate = deferred<{
      conversation_id: string;
      entry_id: string;
      summary_added: boolean;
    }>();
    vi.spyOn(api, "switchConversationBranch").mockImplementation(
      () => gate.promise,
    );
    const toastSpy = vi.spyOn(toast, "success").mockImplementation(() => "1");
    let current = true;
    const { onSwitched } = renderPanel({
      isSessionCurrent: () => current,
    });

    await user.click(await screen.findByText("第二个回答"));
    await user.click(screen.getByRole("button", { name: "切换分支" }));
    await waitFor(() => {
      expect(api.switchConversationBranch).toHaveBeenCalledTimes(1);
    });

    // 模拟 AiPanel 中 key 重挂后的旧实例：父组件身份已指向别的会话。
    current = false;
    await act(async () => {
      gate.resolve({
        conversation_id: "conv-1",
        entry_id: "a2",
        summary_added: false,
      });
      await gate.promise;
    });

    expect(onSwitched).not.toHaveBeenCalled();
    expect(toastSpy).not.toHaveBeenCalled();
  });

  it("切换请求在途时禁用取消，并阻止 Esc 关闭确认弹窗", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "getConversationTree").mockResolvedValue({
      active_entry_id: "root",
      nodes: makeNodes(),
    });
    const gate = deferred<{
      conversation_id: string;
      entry_id: string;
      summary_added: boolean;
    }>();
    vi.spyOn(api, "switchConversationBranch").mockImplementation(
      () => gate.promise,
    );
    vi.spyOn(toast, "success").mockImplementation(() => "1");
    const { onSwitched } = renderPanel();

    await user.click(await screen.findByText("第二个回答"));
    await user.click(screen.getByRole("button", { name: "切换分支" }));

    const cancel = await screen.findByRole("button", { name: "取消" });
    expect(cancel).toBeDisabled();
    await user.click(cancel);
    await user.keyboard("{Escape}");
    // 取消与 Esc 均不得关闭确认框。
    expect(screen.getByRole("dialog")).toBeInTheDocument();

    await act(async () => {
      gate.resolve({
        conversation_id: "conv-1",
        entry_id: "a2",
        summary_added: false,
      });
      await gate.promise;
    });

    await waitFor(() => {
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });
    expect(onSwitched).toHaveBeenCalledWith("conv-1");
  });

  it("切换成功后同时失效会话树与 context 查询，刷新分支视图", async () => {
    const user = userEvent.setup();
    const treeSpy = vi.spyOn(api, "getConversationTree").mockResolvedValue({
      active_entry_id: "root",
      nodes: makeNodes(),
    });
    vi.spyOn(api, "switchConversationBranch").mockResolvedValue({
      conversation_id: "conv-1",
      entry_id: "a2",
      summary_added: false,
    });
    vi.spyOn(toast, "success").mockImplementation(() => "1");
    const { client } = renderPanel();

    // 预置 context 查询缓存：切换分支会改写当前分支的消息视图与上下文占用。
    client.setQueryData(["context", "ws-1", "conv-1"], { used: 10, limit: 1000 });
    expect(client.getQueryState(["context", "ws-1", "conv-1"])?.isInvalidated).toBe(false);
    expect(treeSpy).toHaveBeenCalledTimes(1);

    await user.click(await screen.findByText("第二个回答"));
    await user.click(screen.getByRole("button", { name: "切换分支" }));

    // context 查询无观察者，失效标记会保留；会话树查询会被重新拉取。
    await waitFor(() => {
      expect(client.getQueryState(["context", "ws-1", "conv-1"])?.isInvalidated).toBe(true);
    });
    await waitFor(() => {
      expect(treeSpy.mock.calls.length).toBeGreaterThanOrEqual(2);
    });
  });

  it("切换请求在途态上抛给父组件，结束后复位", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "getConversationTree").mockResolvedValue({
      active_entry_id: "root",
      nodes: makeNodes(),
    });
    const gate = deferred<{
      conversation_id: string;
      entry_id: string;
      summary_added: boolean;
    }>();
    vi.spyOn(api, "switchConversationBranch").mockImplementation(() => gate.promise);
    vi.spyOn(toast, "success").mockImplementation(() => "1");
    const onSwitchPendingChange = vi.fn();
    renderPanel({ onSwitchPendingChange });

    await user.click(await screen.findByText("第二个回答"));
    await user.click(screen.getByRole("button", { name: "切换分支" }));

    // 提交期间父组件必须收到 true，才能阻断发送、自动出队与切换类快捷键。
    await waitFor(() => {
      expect(onSwitchPendingChange).toHaveBeenLastCalledWith(true);
    });

    await act(async () => {
      gate.resolve({
        conversation_id: "conv-1",
        entry_id: "a2",
        summary_added: false,
      });
      await gate.promise;
    });

    await waitFor(() => {
      expect(onSwitchPendingChange).toHaveBeenLastCalledWith(false);
    });
  });
});
