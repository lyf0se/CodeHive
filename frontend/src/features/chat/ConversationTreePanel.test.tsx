import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { toast } from "sonner";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useLocaleStore } from "@/i18n";
import { api, ApiError, type ConversationTreeNode } from "@/lib/api";

import {
  ConversationTreePanel,
  buildConversationTreeRows,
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
  } = {},
) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const onSwitched = overrides.onSwitched ?? vi.fn();
  const onClose = overrides.onClose ?? vi.fn();
  const tree = (disabled: boolean) => (
    <QueryClientProvider client={client}>
      <ConversationTreePanel
        workspaceId="ws-1"
        conversationId="conv-1"
        open
        disabled={disabled}
        onClose={onClose}
        onSwitched={onSwitched}
      />
    </QueryClientProvider>
  );
  const view = render(tree(overrides.disabled ?? false));
  return {
    ...view,
    onSwitched,
    onClose,
    // 复用同一 QueryClient，模拟会话在确认框打开后进入生成态。
    rerenderDisabled: (disabled: boolean) => view.rerender(tree(disabled)),
  };
}

beforeEach(() => {
  useLocaleStore.setState({ locale: "zh" });
});

describe("buildConversationTreeRows", () => {
  it("按 parent_id 还原先序树并计算缩进层级", () => {
    const rows = buildConversationTreeRows(makeNodes());
    expect(rows.map((row) => [row.node.id, row.depth])).toEqual([
      ["root", 0],
      ["a1", 1],
      ["deep", 2],
      ["a2", 1],
    ]);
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
  it("渲染树形缩进、kind/role 与截断预览，并高亮活动节点", async () => {
    vi.spyOn(api, "getConversationTree").mockResolvedValue({
      active_entry_id: "a1",
      nodes: makeNodes(),
    });

    renderPanel();

    const items = await screen.findAllByRole("treeitem");
    expect(items.map((item) => item.getAttribute("data-depth"))).toEqual([
      "0",
      "1",
      "2",
      "1",
    ]);
    // 缩进通过按钮 padding-left 递增体现。
    expect(
      Number.parseInt(
        items[2].querySelector("button")?.style.paddingLeft ?? "0",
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
    expect(screen.getByText(/branch_summary/)).toBeInTheDocument();
    expect(screen.getByText(/compaction/)).toBeInTheDocument();
    expect(screen.getByText(/message · assistant/)).toBeInTheDocument();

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
});
