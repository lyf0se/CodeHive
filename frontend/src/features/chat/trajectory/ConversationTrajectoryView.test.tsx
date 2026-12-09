import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useLocaleStore } from "@/i18n";
import { api } from "@/lib/api";
import type { ConversationTrace } from "@/lib/types";
import { ConversationTrajectoryView } from "./ConversationTrajectoryView";

function makeTrace(): ConversationTrace {
  const t0 = 1_700_000_000_000;
  return {
    conversation_id: "conv-1",
    model: "deepseek-chat",
    provider: "custom",
    entries: [
      {
        id: "user-1",
        index: 1,
        turn: 1,
        step: 0,
        kind: "user",
        status: "completed",
        label: "图片 ×1 · 还是延迟",
        args_preview: "",
        output_preview: "",
        output_detail: "还是延迟",
        is_error: false,
        started_at_ms: t0,
        duration_ms: 10,
        attachments: [
          {
            id: "att-1",
            name: "shot.png",
            mime_type: "image/png",
            size_bytes: 2048,
          },
        ],
      },
      {
        id: "ctx-1",
        index: 2,
        turn: 1,
        step: 0,
        kind: "context",
        status: "completed",
        label: "<system-reminder> Time sampled while preparing turn 1",
        args_preview: "",
        output_preview: "",
        output_detail: "<system-reminder>\nTime sampled while preparing turn 1\n</system-reminder>",
        is_error: false,
        started_at_ms: t0 + 15,
        duration_ms: 5,
      },
      {
        id: "asst-1",
        index: 3,
        turn: 1,
        step: 1,
        kind: "message",
        status: "completed",
        label: "我先检查一下节点延迟",
        args_preview: "",
        output_preview: "",
        output_detail: "我先检查一下节点延迟",
        thinking: "先用 ping 检测各中转节点",
        is_error: false,
        started_at_ms: t0 + 50,
        duration_ms: 2400,
        ttft_ms: 400,
        decoding_ms: 2000,
        model: "deepseek-chat",
        provider: "custom",
        usage: {
          input_tokens: 1500,
          output_tokens: 220,
          cache_read_tokens: 800,
          cache_write_tokens: 0,
          reasoning_tokens: 0,
          cost_usd: 0.0012,
        },
        request_index: 1,
      },
      {
        id: "tool-1",
        index: 4,
        turn: 1,
        step: 1,
        kind: "tool",
        status: "completed",
        label: "bash",
        args_preview: '{"command":"ping -n 10 42.186.187.203"}',
        output_preview: "Packets: Sent = 10, Received = 10, Lost = 0",
        input_detail: { command: "ping -n 10 42.186.187.203" },
        output_detail: "Ping statistics for 42.186.187.203:\n    Packets: Sent = 10, Received = 10, Lost = 0",
        tool_name: "bash",
        tool_call_id: "call-1",
        parent_id: "asst-1",
        is_error: false,
        started_at_ms: 1_796_036_259_995,
        duration_ms: 18719,
      },
      {
        id: "sub-1",
        index: 5,
        turn: 1,
        step: 1,
        kind: "subtool",
        status: "completed",
        label: "grep_search",
        args_preview: '{"query":"relay_split"}',
        output_preview: "3 matches",
        input_detail: { query: "relay_split" },
        output_detail: "3 matches found in config",
        tool_name: "grep_search",
        tool_call_id: "call-sub-1",
        parent_id: "tool-1",
        is_error: false,
        started_at_ms: 1_796_036_260_500,
        duration_ms: 320,
      },
    ],
    tool_schemas: {
      bash: {
        name: "bash",
        description: "Execute a Bash command in a non-login shell.",
        parameters: {
          type: "object",
          properties: {
            command: { type: "string" },
          },
          required: ["command"],
        },
      },
      grep_search: {
        name: "grep_search",
        description: "Search text across files.",
        parameters: {
          type: "object",
          properties: {
            query: { type: "string" },
          },
        },
      },
    },
  };
}

function renderTrajectory(onSwitchToChat = vi.fn()) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return {
    onSwitchToChat,
    ...render(
      <QueryClientProvider client={client}>
        <ConversationTrajectoryView
          workspaceId="ws-1"
          conversationId="conv-1"
          messages={[]}
          pending={false}
          onSwitchToChat={onSwitchToChat}
        />
      </QueryClientProvider>,
    ),
  };
}

beforeEach(() => {
  useLocaleStore.setState({ locale: "zh" });
  Element.prototype.scrollIntoView = vi.fn();
  vi.restoreAllMocks();
  vi.spyOn(api, "conversationTrace").mockResolvedValue(makeTrace());
});

describe("ConversationTrajectoryView", () => {
  it("渲染 DSH 顶部标签、三泳道时间线与账本记录，并支持点击切回对话", async () => {
    const user = userEvent.setup();
    const { onSwitchToChat } = renderTrajectory();

    expect(await screen.findByText("图片 ×1 · 还是延迟")).toBeInTheDocument();
    expect(screen.getByText("输入")).toBeInTheDocument();
    expect(screen.getByText("模型")).toBeInTheDocument();
    expect(screen.getAllByText("工具").length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText("deepseek-chat")).toBeInTheDocument();
    expect(screen.getByText("bash")).toBeInTheDocument();
    expect(screen.getByText("grep_search")).toBeInTheDocument();

    await user.click(screen.getByRole("tab", { name: "对话" }));
    expect(onSwitchToChat).toHaveBeenCalledTimes(1);
  });

  it("点击工具行打开右侧检查器，验证概述/Schema/计时/层级跳转与关闭", async () => {
    const user = userEvent.setup();
    renderTrajectory();

    await screen.findByText("bash");
    await user.click(screen.getByText("bash"));

    // 头部位置与五个检查器标签页
    expect(screen.getByText("第 1 轮 · 第 1 步")).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "概述" })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "参数" })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "结果" })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Schema" })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "计时" })).toBeInTheDocument();

    // 概述里包含状态、Schema 描述、毫秒千分位时长
    expect(screen.getByText("已完成")).toBeInTheDocument();
    expect(screen.getByText("Execute a Bash command in a non-login shell.")).toBeInTheDocument();
    expect(screen.getByText("18,719 毫秒")).toBeInTheDocument();

    // 切到 Schema Tab
    await user.click(screen.getByRole("tab", { name: "Schema" }));
    expect(screen.getAllByText("参数").length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText(/properties/)).toBeInTheDocument();

    // 切回概述并点击“开始时间”切换本地时间与 Unix 时间戳
    await user.click(screen.getByRole("tab", { name: "概述" }));
    const unixValue = (1_796_036_259_995 / 1000).toFixed(3);
    const tsButton = screen.getByTitle("点击切换 Unix 时间戳");
    await user.click(tsButton);
    expect(screen.getByText(unixValue)).toBeInTheDocument();

    // 点击层级父项“助手消息”跳转至助手记录
    await user.click(screen.getByRole("button", { name: "助手消息" }));
    expect(screen.getByRole("tab", { name: "用量" })).toBeInTheDocument();

    // 点击关闭按钮收起检查器
    await user.click(screen.getByRole("button", { name: "关闭详情" }));
    await waitFor(() => {
      expect(screen.queryByRole("tab", { name: "用量" })).not.toBeInTheDocument();
    });
  });

  it("支持时长切换、轮次/调用/子调用折叠，以及搜索穿透已折叠子调用", async () => {
    const user = userEvent.setup();
    const { container } = renderTrajectory();
    await screen.findByText("grep_search");

    // 切换“时长”模式
    const durationBtn = screen.getByRole("button", { name: /时长/ });
    expect(durationBtn).toHaveAttribute("aria-pressed", "false");
    await user.click(durationBtn);
    expect(durationBtn).toHaveAttribute("aria-pressed", "true");

    // 收起子调用，应显示摘要行并隐藏 grep_search
    await user.click(screen.getByRole("button", { name: "子调用" }));
    expect(screen.queryByText("grep_search")).not.toBeInTheDocument();
    expect(screen.getByText("已收起子调用（1 个子调用）")).toBeInTheDocument();

    // 搜索已折叠的子调用关键字，应当直接搜出并展示
    const searchInput = screen.getByRole("searchbox", { name: "搜索" });
    await user.type(searchInput, "relay_split");
    expect(screen.getByText("grep_search")).toBeInTheDocument();

    // 清空搜索恢复折叠状态，再点击摘要行展开
    await user.click(screen.getByRole("button", { name: "清除搜索" }));
    await user.click(screen.getByText("已收起子调用（1 个子调用）"));
    expect(screen.getByText("grep_search")).toBeInTheDocument();

    // 收起调用
    await user.click(screen.getByRole("button", { name: "调用" }));
    expect(screen.getByText("已收起调用（1 个工具调用）")).toBeInTheDocument();

    // 点击时间线上的工具跨度块，选中并打开检查器
    const toolSpan = container.querySelector('[data-timeline-entry-id="tool-1"]');
    expect(toolSpan).not.toBeNull();
    fireEvent.pointerDown(toolSpan!, { button: 0, clientX: 100, pointerId: 1 });
    fireEvent.pointerUp(toolSpan!, { button: 0, clientX: 100, pointerId: 1 });
    expect(await screen.findByRole("tab", { name: "Schema" })).toBeInTheDocument();
  });

  it("支持全屏展开与收起", async () => {
    const user = userEvent.setup();
    renderTrajectory();
    await screen.findByText("bash");

    await user.click(screen.getByRole("button", { name: "全屏查看轨迹" }));
    expect(screen.getByRole("button", { name: "退出全屏" })).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "退出全屏" }));
    expect(screen.getByRole("button", { name: "全屏查看轨迹" })).toBeInTheDocument();
  });
});
