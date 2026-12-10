import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, renderHook, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createRef, type ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useLocaleStore } from "@/i18n";
import { _consumeChatStreamResponse, api, type ChatStreamHandlers } from "@/lib/api";
import { useApprovalMode } from "@/store/approvalMode";
import { usePlanModeStore } from "@/store/planMode";
import { InlineInteraction } from "./InteractionCards";
import { MessageRow } from "./MessageRow";
import { MessageListSeat } from "./seats/MessageListSeat";
import { useChatSession, type ChatInteraction, type UiMessage } from "./useChatSession";

function createTestWrapper() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return function Wrapper({ children }: { children: ReactNode }) {
    return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
  };
}

function makeSseResponse(frames: string[]): Response {
  const encoder = new TextEncoder();
  return {
    ok: true,
    status: 200,
    body: new ReadableStream<Uint8Array>({
      start(controller) {
        for (const frame of frames) controller.enqueue(encoder.encode(frame));
        controller.close();
      },
    }),
  } as unknown as Response;
}

beforeEach(() => {
  useLocaleStore.setState({ locale: "zh" });
  usePlanModeStore.setState({ enabled: false });
  useApprovalMode.setState({ mode: "ask" });
  window.localStorage.clear();
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("Phase 3 · InlineInteraction 审批与红线控制", () => {
  it("常规工具渲染「允许一次」与「本会话同类放行」，点击回传对应 scope", async () => {
    const user = userEvent.setup();
    const onResolve = vi.fn().mockResolvedValue(undefined);
    const interaction: ChatInteraction = {
      kind: "approval",
      data: {
        id: "int-std-1",
        tool: "run_command",
        args: JSON.stringify({ command: "pytest -q" }),
        can_allow_session: true,
        risk_level: "standard",
      },
    };

    render(
      <InlineInteraction
        interaction={interaction}
        answer=""
        setAnswer={vi.fn()}
        onResolve={onResolve}
      />,
    );

    expect(screen.queryByRole("alert")).not.toBeInTheDocument();

    const allowOnceBtn = screen.getByRole("button", { name: "允许一次" });
    const allowSessionBtn = screen.getByRole("button", { name: "本会话同类放行" });
    expect(allowOnceBtn).toBeInTheDocument();
    expect(allowSessionBtn).toBeInTheDocument();

    await user.click(allowOnceBtn);
    expect(onResolve).toHaveBeenCalledWith({ approved: true, scope: "once" });

    await user.click(allowSessionBtn);
    expect(onResolve).toHaveBeenCalledWith({ approved: true, scope: "session" });
  });

  it("risk_level=dangerous 时隐藏「本会话同类放行」并展示高危红线提示", () => {
    const onResolve = vi.fn().mockResolvedValue(undefined);
    const interaction: ChatInteraction = {
      kind: "approval",
      data: {
        id: "int-danger-1",
        tool: "run_command",
        args: JSON.stringify({ command: "rm -rf /tmp/demo" }),
        can_allow_session: true,
        risk_level: "dangerous",
      },
    };

    render(
      <InlineInteraction
        interaction={interaction}
        answer=""
        setAnswer={vi.fn()}
        onResolve={onResolve}
      />,
    );

    expect(screen.queryByRole("button", { name: "本会话同类放行" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "允许一次" })).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("高危操作红线：需逐次人工确认");
  });

  it("can_allow_session=false 时同样隐藏同类放行按钮并展示红线提示", () => {
    const interaction: ChatInteraction = {
      kind: "approval",
      data: {
        id: "int-danger-2",
        tool: "edit_file",
        args: "path=.env",
        can_allow_session: false,
        risk_level: "standard",
      },
    };

    render(
      <InlineInteraction
        interaction={interaction}
        answer=""
        setAnswer={vi.fn()}
        onResolve={vi.fn().mockResolvedValue(undefined)}
      />,
    );

    expect(screen.queryByRole("button", { name: "本会话同类放行" })).not.toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("高危操作红线：需逐次人工确认");
  });

  it("填写拒绝理由后展示「拒绝并反馈」并透传纠偏原因", async () => {
    const user = userEvent.setup();
    const onResolve = vi.fn().mockResolvedValue(undefined);
    const interaction: ChatInteraction = {
      kind: "approval",
      data: {
        id: "int-reject-1",
        tool: "edit_file",
        args: "path=config.ts",
      },
    };

    render(
      <InlineInteraction
        interaction={interaction}
        answer="不要硬编码密钥，请读取环境变量"
        setAnswer={vi.fn()}
        onResolve={onResolve}
      />,
    );

    const denyBtn = screen.getByRole("button", { name: "拒绝并反馈" });
    await user.click(denyBtn);
    expect(onResolve).toHaveBeenCalledWith({
      approved: false,
      answer: "不要硬编码密钥，请读取环境变量",
    });
  });
});

describe("Phase 3 · MessageRow 本轮检查点回滚与完整计划批准", () => {
  it("携带 turnCheckpointId 与 changedFiles 时展示「撤回本轮全部改动」，两步确认回滚并支持恢复改动", async () => {
    const user = userEvent.setup();
    const restoreSpy = vi
      .spyOn(api, "restoreCheckpoint")
      .mockResolvedValueOnce({
        ok: true,
        restored_files: ["src/auth.ts", "src/login.ts"],
        checkpoint_id: "cp-turn-abc",
        redo_checkpoint_id: "cp-redo-123",
      })
      .mockResolvedValueOnce({
        ok: true,
        restored_files: ["src/auth.ts", "src/login.ts"],
        checkpoint_id: "cp-redo-123",
      });
    const onRestoreCheckpoint = vi.fn();

    const message: UiMessage = {
      id: "msg-turn-1",
      role: "assistant",
      content: "已完成认证模块改造。",
      changedFiles: [
        { path: "src/auth.ts", status: "M" },
        { path: "src/login.ts", status: "M" },
      ],
      turnCheckpointId: "cp-turn-abc",
      streaming: false,
    };

    render(
      <MessageRow
        message={message}
        workspaceId="ws-1"
        conversationId="conv-1"
        onCitation={vi.fn()}
        onRestoreCheckpoint={onRestoreCheckpoint}
      />,
    );

    const undoBtn = screen.getByRole("button", { name: "撤回本轮全部改动" });
    expect(undoBtn).toBeInTheDocument();

    // 第一步仅进入确认态，不直接执行回滚
    await user.click(undoBtn);
    expect(restoreSpy).not.toHaveBeenCalled();

    // 点击取消回到初始状态
    await user.click(screen.getByRole("button", { name: "取消" }));
    expect(screen.getByRole("button", { name: "撤回本轮全部改动" })).toBeInTheDocument();

    // 再次点击后确认回滚
    await user.click(screen.getByRole("button", { name: "撤回本轮全部改动" }));
    await user.click(screen.getByRole("button", { name: "确认撤回" }));

    await waitFor(() => {
      expect(restoreSpy).toHaveBeenCalledWith("ws-1", "conv-1", "cp-turn-abc");
    });
    await waitFor(() => {
      expect(onRestoreCheckpoint).toHaveBeenCalledWith("cp-turn-abc");
    });

    // 回滚完成后显示「已撤回」与「恢复改动」按钮，支持无损 Redo
    expect(screen.getByText("已撤回")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "恢复改动" }));
    await waitFor(() => {
      expect(restoreSpy).toHaveBeenLastCalledWith("ws-1", "conv-1", "cp-redo-123");
    });
    await waitFor(() => {
      expect(screen.getByRole("button", { name: "撤回本轮全部改动" })).toBeInTheDocument();
    });
  });

  it("点击计划卡片「批准并开始执行」时传入完整 Markdown 文本而非仅第一行标题", async () => {
    const user = userEvent.setup();
    const onProceedPlan = vi.fn();
    const fullPlanMarkdown = [
      "# 执行计划",
      "",
      "1. 修改 `backend/app/api/chat.py` 新增 `/status` 端点",
      "2. 更新 `frontend/src/lib/api.ts` SSE 解析逻辑",
      "3. 补充端到端验证测试",
    ].join("\n");

    const message: UiMessage = {
      id: "msg-plan-1",
      role: "assistant",
      content: fullPlanMarkdown,
      streaming: false,
    };

    render(
      <MessageRow
        message={message}
        onCitation={vi.fn()}
        onProceedPlan={onProceedPlan}
        canApprovePlan
      />,
    );

    const approveBtn = screen.getByRole("button", { name: "批准并开始执行" });
    await user.click(approveBtn);

    expect(onProceedPlan).toHaveBeenCalledTimes(1);
    expect(onProceedPlan).toHaveBeenCalledWith(fullPlanMarkdown);
  });

  it("未开启 /plan 模式时（canApprovePlan=false），含编号列表的普通回复不误弹批准执行卡片", () => {
    const message: UiMessage = {
      id: "msg-normal-numbered",
      role: "assistant",
      content: "读代码发现的两处问题：\n1. index.html 调用参数错误\n2. do_OPTIONS 返回 204 不应带 body",
      streaming: false,
    };

    render(
      <MessageRow
        message={message}
        onCitation={vi.fn()}
        onProceedPlan={vi.fn()}
      />,
    );

    expect(screen.queryByRole("button", { name: "批准并开始执行" })).toBeNull();
  });

  it("当 canApprovePlan=true 时普通文本助手消息也能展示计划批准卡片", async () => {
    const user = userEvent.setup();
    const onProceedPlan = vi.fn();
    const message: UiMessage = {
      id: "msg-plan-2",
      role: "assistant",
      content: "我将先检查路由注册，再补充缺失的单元测试。",
      streaming: false,
    };

    render(
      <MessageRow
        message={message}
        onCitation={vi.fn()}
        onProceedPlan={onProceedPlan}
        canApprovePlan
      />,
    );

    await user.click(screen.getByRole("button", { name: "批准并开始执行" }));
    expect(onProceedPlan).toHaveBeenCalledWith(message.content);
  });

  it("交错工作流默认在完成后折叠仅展示最终回答，展开后支持分别点击查看思考过程与工具输出", async () => {
    const user = userEvent.setup();
    const message: UiMessage = {
      id: "msg-interleaved-1",
      role: "assistant",
      content: "根因已定位并修复完毕。",
      elapsedMs: 12000,
      streaming: false,
      steps: [
        {
          id: "think-0",
          tool: "thinking",
          kind: "reasoning",
          text: "先核实 app.py 的启动参数",
          status: "done",
          duration_s: 1.5,
        },
        {
          id: "note-0",
          tool: "text",
          kind: "text",
          text: "直接查看入口文件的真实定义。",
          status: "done",
        },
        {
          id: "tool-1",
          tool: "read_file",
          args: "path=app.py",
          summary: "app.py",
          output: "from fastapi import FastAPI\napp = FastAPI()",
          status: "done",
          duration_s: 0.02,
        },
      ],
    };

    render(<MessageRow message={message} onCitation={vi.fn()} />);

    // 默认折叠仅呈现顶层工作耗时与下方最终回答，过渡叙述与工具详情默认收起
    const topToggle = screen.getByRole("button", { name: "展开 / 收起步骤" });
    expect(topToggle).toHaveTextContent("工作了 12.0s");
    expect(topToggle).toHaveAttribute("aria-expanded", "false");
    expect(screen.getByText("根因已定位并修复完毕。")).toBeInTheDocument();
    expect(screen.queryByText("直接查看入口文件的真实定义。")).not.toBeInTheDocument();

    // 展开工作流：可见交错的思考行、过渡叙述与极简单行工具
    await user.click(topToggle);
    expect(screen.getByText("直接查看入口文件的真实定义。")).toBeInTheDocument();
    const thinkToggle = screen.getByRole("button", { name: /思考了 1\.5s/ });
    expect(thinkToggle).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByText("先核实 app.py 的启动参数")).not.toBeInTheDocument();

    await user.click(thinkToggle);
    expect(screen.getByText("先核实 app.py 的启动参数")).toBeInTheDocument();

    const toolRow = screen.getByRole("button", { name: /read_file/ });
    expect(toolRow).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByText(/from fastapi import FastAPI/)).not.toBeInTheDocument();

    await user.click(toolRow);
    expect(screen.getByText(/from fastapi import FastAPI/)).toBeInTheDocument();
  });
});

describe("Phase 3 · useChatSession 断线恢复与 Plan 转执行", () => {
  it("openConversation 检测到 running=true 与 pending_interactions 时自动恢复交互卡并重连 SSE 流", async () => {
    vi.spyOn(api, "conversations").mockResolvedValue([]);
    vi.spyOn(api, "messages").mockResolvedValue([
      {
        id: "u-1",
        role: "user",
        content: "帮我运行测试并修复错误",
        citations: [],
        created_at: "2026-11-20T00:00:00Z",
      },
    ]);
    vi.spyOn(api, "conversationStatus").mockResolvedValue({
      running: true,
      finished: false,
      last_seq: 3,
      pending_interactions: [
        {
          id: "int-reconn-1",
          kind: "approval",
          payload: {
            tool: "run_tests",
            args: JSON.stringify({ command: "pytest -q" }),
            can_allow_session: true,
            risk_level: "standard",
          },
        },
      ],
    });

    let resolveReconnect!: () => void;
    let capturedHandlers: (ChatStreamHandlers & { afterSeq?: number }) | undefined;
    const reconnectSpy = vi
      .spyOn(api, "reconnectConversationStream")
      .mockImplementation(async (_wsId, _convId, handlers) => {
        capturedHandlers = handlers;
        await new Promise<void>((resolve) => {
          resolveReconnect = resolve;
        });
      });

    const { result } = renderHook(() => useChatSession("ws-1"), {
      wrapper: createTestWrapper(),
    });

    let openPromise!: Promise<boolean>;
    act(() => {
      openPromise = result.current.openConversation("conv-1");
    });

    await waitFor(() => {
      expect(reconnectSpy).toHaveBeenCalledWith(
        "ws-1",
        "conv-1",
        expect.objectContaining({ afterSeq: 0 }),
      );
    });

    // 确认挂起审批卡片与流式占位消息均已立即恢复。
    expect(result.current.interaction).toEqual({
      kind: "approval",
      data: {
        id: "int-reconn-1",
        tool: "run_tests",
        args: JSON.stringify({ command: "pytest -q" }),
        server: undefined,
        can_allow_session: true,
        risk_level: "standard",
      },
    });
    expect(result.current.pending).toBe(true);
    expect(result.current.messages.at(-1)?.streaming).toBe(true);

    // 推送重连后的增量事件与完成事件（含 turn_checkpoint_id）。
    act(() => {
      capturedHandlers?.onEventId?.("4");
      capturedHandlers?.onDelta?.("测试已通过。");
      capturedHandlers?.onDone?.({
        conversation_id: "conv-1",
        message_id: "a-1",
        citations: [],
        content: "测试已通过。",
        changed_files: [{ path: "src/app.ts", status: "M" }],
        turn_checkpoint_id: "cp-turn-99",
      });
      resolveReconnect();
    });

    await act(async () => {
      await openPromise;
    });

    expect(result.current.pending).toBe(false);
    expect(result.current.interaction).toBeNull();
    const lastMessage = result.current.messages.at(-1);
    expect(lastMessage).toMatchObject({
      id: "a-1",
      role: "assistant",
      content: "测试已通过。",
      streaming: false,
      turnCheckpointId: "cp-turn-99",
    });
  });

  it("resolveInteraction 透传 scope 参数并在 approvePlan 中自动关闭 planMode 并触发 approvePlanStream", async () => {
    vi.spyOn(api, "conversations").mockResolvedValue([]);
    vi.spyOn(api, "messages").mockResolvedValue([
      {
        id: "a-plan-1",
        role: "assistant",
        content: "## 执行计划\n1. 修改 api.ts\n2. 运行单测",
        citations: [],
        created_at: "2026-11-20T00:00:00Z",
      },
    ]);
    vi.spyOn(api, "conversationStatus").mockRejectedValue(new Error("status unavailable"));
    const resolveSpy = vi
      .spyOn(api, "resolveInteraction")
      .mockResolvedValue({ ok: true });

    const approveSpy = vi
      .spyOn(api, "approvePlanStream")
      .mockImplementation(async (_wsId, convId, _body, handlers) => {
        handlers.onTodo?.([
          { content: "修改 api.ts", status: "in_progress" },
          { content: "运行单测", status: "pending" },
        ]);
        handlers.onApproval?.({
          id: "int-plan-exec-1",
          tool: "edit_file",
          args: "path=api.ts",
          can_allow_session: true,
          risk_level: "standard",
        });
        handlers.onDelta?.("已按计划完成改动。");
        handlers.onDone?.({
          conversation_id: convId,
          message_id: "a-exec-2",
          citations: [],
          content: "已按计划完成改动。",
          turn_checkpoint_id: "cp-turn-plan-1",
        });
      });

    usePlanModeStore.getState().setEnabled(true);

    const { result } = renderHook(() => useChatSession("ws-1"), {
      wrapper: createTestWrapper(),
    });

    await act(async () => {
      await result.current.openConversation("conv-plan-1");
    });

    expect(result.current.planMode).toBe(true);

    await act(async () => {
      await result.current.approvePlan(undefined, "优先保证类型安全");
    });

    expect(usePlanModeStore.getState().enabled).toBe(false);
    expect(result.current.planMode).toBe(false);
    expect(approveSpy).toHaveBeenCalledWith(
      "ws-1",
      "conv-plan-1",
      {
        plan_text: "## 执行计划\n1. 修改 api.ts\n2. 运行单测",
        feedback: "优先保证类型安全",
        approval_mode: "ask",
        require_isolation: false,
        terminal_shell: "powershell",
      },
      expect.any(Object),
    );

    const execMsg = result.current.messages.at(-1);
    expect(execMsg).toMatchObject({
      id: "a-exec-2",
      content: "已按计划完成改动。",
      turnCheckpointId: "cp-turn-plan-1",
      todos: [
        { content: "修改 api.ts", status: "in_progress" },
        { content: "运行单测", status: "pending" },
      ],
    });

    // 验证如果审批卡片在流中被挂起后执行 session 放行，scope 能完整透传给后端。
    let capturedApprovalHandlers: ChatStreamHandlers | undefined;
    vi.spyOn(api, "chatStream").mockImplementation(async (_wsId, _body, handlers) => {
      capturedApprovalHandlers = handlers;
      handlers.onApproval?.({
        id: "int-session-1",
        tool: "run_command",
        args: '{"command":"npm test"}',
        can_allow_session: true,
        risk_level: "standard",
      });
    });

    await act(async () => {
      await result.current.send("继续执行测试");
    });
    expect(capturedApprovalHandlers).toBeDefined();
    expect(result.current.interaction?.data.id).toBe("int-session-1");

    await act(async () => {
      await result.current.resolveInteraction({ approved: true, scope: "session" });
    });

    expect(resolveSpy).toHaveBeenCalledWith("ws-1", "int-session-1", {
      approved: true,
      scope: "session",
    });
  });

  it("共享 SSE 消费 helper _consumeChatStreamResponse 正确透传 event id 与新增字段", async () => {
    const onEventId = vi.fn();
    const onApproval = vi.fn();
    const onDone = vi.fn();

    const response = makeSseResponse([
      'id: 1\nevent: approval\ndata: {"id":"ap-1","tool":"run_command","can_allow_session":false,"risk_level":"dangerous"}\n\n',
      'id: 2\nevent: done\ndata: {"conversation_id":"c-1","message_id":"m-1","citations":[],"turn_checkpoint_id":"cp-turn-7"}\n\n',
    ]);

    await _consumeChatStreamResponse(response, { onEventId, onApproval, onDone });

    expect(onEventId).toHaveBeenNthCalledWith(1, "1");
    expect(onEventId).toHaveBeenNthCalledWith(2, "2");
    expect(onApproval).toHaveBeenCalledWith({
      id: "ap-1",
      tool: "run_command",
      can_allow_session: false,
      risk_level: "dangerous",
    });
    expect(onDone).toHaveBeenCalledWith({
      conversation_id: "c-1",
      message_id: "m-1",
      citations: [],
      turn_checkpoint_id: "cp-turn-7",
    });
  });

  it("openConversation 可恢复 question 类型挂起交互，且无会话时 approvePlan 回退至普通流", async () => {
    vi.spyOn(api, "conversations").mockResolvedValue([]);
    vi.spyOn(api, "messages").mockResolvedValue([]);
    vi.spyOn(api, "conversationStatus").mockResolvedValue({
      running: false,
      finished: false,
      last_seq: 2,
      pending_interactions: [
        {
          id: "q-reconn-1",
          kind: "question",
          payload: {
            question: "请选择要使用的测试框架",
            options: ["pytest", "unittest"],
            allow_free_text: false,
          },
        },
      ],
    });

    const { result } = renderHook(() => useChatSession("ws-1"), {
      wrapper: createTestWrapper(),
    });

    await act(async () => {
      await result.current.openConversation("conv-q-1");
    });

    expect(result.current.interaction).toEqual({
      kind: "question",
      data: {
        id: "q-reconn-1",
        question: "请选择要使用的测试框架",
        options: ["pytest", "unittest"],
        allow_free_text: false,
      },
    });

    // 重置为无会话状态后验证 approvePlan 回退到 chatStream 并关闭 planMode。
    act(() => {
      result.current.startNewSession();
      usePlanModeStore.getState().setEnabled(true);
    });

    const chatStreamSpy = vi
      .spyOn(api, "chatStream")
      .mockImplementation(async (_wsId, _body, handlers) => {
        handlers.onDone?.({
          conversation_id: "conv-new-1",
          message_id: "m-new-1",
          citations: [],
          content: "已回退执行完成。",
        });
      });

    await act(async () => {
      await result.current.approvePlan("1. 初始化配置\n2. 运行验证");
    });

    expect(usePlanModeStore.getState().enabled).toBe(false);
    expect(chatStreamSpy).toHaveBeenCalledWith(
      "ws-1",
      expect.objectContaining({
        message: "1. 初始化配置\n2. 运行验证",
        plan_mode: false,
      }),
      expect.any(Object),
    );
  });
});

describe("Phase 3 · MessageListSeat props-only 透传集成", () => {
  it("通过 MessageListSeat 透传 workspaceId/conversationId/onProceedPlan/onRestoreCheckpoint 与 scope 审批", async () => {
    const user = userEvent.setup();
    const onProceedPlan = vi.fn();
    const onRestoreCheckpoint = vi.fn();
    const onResolve = vi.fn().mockResolvedValue(undefined);
    vi.spyOn(api, "restoreCheckpoint").mockResolvedValue({
      ok: true,
      restored_files: ["src/index.ts"],
    });

    const planText = "## 实施方案\n1. 更新路由\n2. 跑通回归测试";
    render(
      <MessageListSeat
        scrollerRef={createRef<HTMLDivElement>()}
        onScroll={vi.fn()}
        workspaceId="ws-seat"
        conversationId="conv-seat"
        messages={[
          {
            id: "m-seat-1",
            role: "assistant",
            content: planText,
            changedFiles: [{ path: "src/index.ts", status: "M" }],
            turnCheckpointId: "cp-turn-seat",
            streaming: false,
          },
        ]}
        storedInteractions={[]}
        interaction={{
          kind: "approval",
          data: {
            id: "int-seat-1",
            tool: "run_command",
            can_allow_session: true,
            risk_level: "standard",
          },
        }}
        answer=""
        setAnswer={vi.fn()}
        onResolve={onResolve}
        pending={false}
        hideTodosIndex={-1}
        onCitation={vi.fn()}
        onEdit={vi.fn()}
        onRegenerate={vi.fn()}
        onOpenFile={vi.fn()}
        onOpenRun={vi.fn()}
        onProceedPlan={onProceedPlan}
        canApprovePlan
        onRestoreCheckpoint={onRestoreCheckpoint}
        home={{
          workspaceName: "CodeHive",
          hasIndex: true,
          changesCount: 0,
          suggestions: [],
          onOpenConversation: vi.fn(),
          onSend: vi.fn(),
        }}
      />,
    );

    await user.click(screen.getByRole("button", { name: "批准并开始执行" }));
    expect(onProceedPlan).toHaveBeenCalledWith(planText);

    await user.click(screen.getByRole("button", { name: "撤回本轮全部改动" }));
    await user.click(screen.getByRole("button", { name: "确认撤回" }));
    await waitFor(() => {
      expect(onRestoreCheckpoint).toHaveBeenCalledWith("cp-turn-seat");
    });

    await user.click(screen.getByRole("button", { name: "本会话同类放行" }));
    expect(onResolve).toHaveBeenCalledWith({ approved: true, scope: "session" });
  });
});

describe("useChatSession 后续消息队列与插话转向闭环", () => {
  it("流式生成中 send() 统一进入后续消息队列，支持编辑/提升插话/状态切换；stop() 保留队列并暂停自动出队", async () => {
    let resolveFirstStream!: () => void;
    const firstStreamGate = new Promise<void>((resolve) => {
      resolveFirstStream = resolve;
    });
    let activeHandlers: ChatStreamHandlers | undefined;

    vi.spyOn(api, "chatStream").mockImplementation(async (_wsId, _body, handlers) => {
      activeHandlers = handlers;
      handlers.onMeta?.({
        conversation_id: "conv-queue-1",
        citations: [],
        injection_warnings: [],
      });
      await firstStreamGate;
      handlers.onDone?.({
        conversation_id: "conv-queue-1",
        message_id: "m-1",
        citations: [],
        content: "第一轮完成",
      });
    });
    const interjectSpy = vi
      .spyOn(api, "interject")
      .mockResolvedValue({ ok: true, message_id: "m-steer-1" });

    const { result } = renderHook(() => useChatSession("ws-1"), {
      wrapper: createTestWrapper(),
    });

    let firstPromise!: Promise<void>;
    act(() => {
      firstPromise = result.current.send("第一条问题");
    });

    await waitFor(() => {
      expect(result.current.pending).toBe(true);
      expect(result.current.conversationId).toBe("conv-queue-1");
    });

    // 1. 运行中 send() 不再提前落成普通聊天气泡，而是进入后续消息队列
    await act(async () => {
      await result.current.send("后续指令 A");
      await result.current.send("后续指令 B");
    });
    expect(result.current.queued.map((q) => q.text)).toEqual(["后续指令 A", "后续指令 B"]);
    expect(result.current.messages.some((m) => m.content === "后续指令 A")).toBe(false);

    // 2. 支持编辑队列条目
    const targetAId = result.current.queued[0].id;
    act(() => {
      result.current.editQueued(targetAId, "改用 ego-browser 验证");
    });
    expect(result.current.queued.map((q) => q.text)).toEqual([
      "改用 ego-browser 验证",
      "后续指令 B",
    ]);

    // 3. 提升为立即插话：追加到末尾（不倒跳到助手气泡前面），先标 pending，收到 steer_applied 后转 applied
    await act(async () => {
      result.current.promoteQueued(targetAId);
    });
    await waitFor(() => {
      expect(interjectSpy).toHaveBeenCalledWith("ws-1", "conv-queue-1", "改用 ego-browser 验证");
    });
    expect(result.current.queued.map((q) => q.text)).toEqual(["后续指令 B"]);
    const lastMsg = result.current.messages[result.current.messages.length - 1];
    expect(lastMsg.role).toBe("user");
    expect(lastMsg.content).toBe("改用 ego-browser 验证");
    expect(lastMsg.interjectStatus).toBe("pending");

    act(() => {
      activeHandlers?.onSteerApplied?.({ message_ids: ["m-steer-1"] });
    });
    const updatedLast = result.current.messages.find((m) => m.id === "m-steer-1");
    expect(updatedLast?.interjectStatus).toBe("applied");

    // 4. 点击 stop() 停止当前生成时保留本地排队消息，不误清空且暂停自动出队
    act(() => {
      result.current.stop();
      resolveFirstStream();
    });
    await act(async () => {
      await firstPromise;
    });
    expect(result.current.pending).toBe(false);
    expect(result.current.queuePaused).toBe(true);
    expect(result.current.queued.map((q) => q.text)).toEqual(["后续指令 B"]);
  });
});
