import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, renderHook, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useLocaleStore } from "@/i18n";
import { api, type ChatStep } from "@/lib/api";
import { formatCombo, matchShortcut, type ShortcutBindings } from "@/lib/shortcuts";
import { useApprovalMode } from "@/store/approvalMode";
import { usePlanModeStore } from "@/store/planMode";
import { useUiPrefs } from "@/store/uiPrefs";
import { useConsoleStore } from "@/features/console/consoleStore";
import { ModelDirectorySection } from "@/features/settings/ModelDirectorySection";
import { SecuritySection } from "@/features/settings/SecuritySection";
import { ComposerSeat } from "./seats/ComposerSeat";
import { requestConversation } from "./conversationBridge";
import { InlineInteraction } from "./InteractionCards";
import { MessageRow } from "./MessageRow";
import { StatusPopover } from "./TurnContext";
import { useChatSession, type UiMessage } from "./useChatSession";

function createWrapper() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return function Wrapper({ children }: { children: ReactNode }) {
    return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
  };
}

beforeEach(() => {
  useLocaleStore.setState({ locale: "zh" });
  usePlanModeStore.setState({ enabled: false });
  useApprovalMode.setState({ mode: "ask" });
  useUiPrefs.setState({
    workSteps: "standard",
    collapseTiming: "afterAnswer",
  });
  window.localStorage.clear();
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("全栈代码审查回归 · 前端核心 P0/P1/P2 修复验证", () => {
  it("InlineInteraction 聚焦「拒绝」按钮按 Enter 不被全局监听抢批，且 Escape 仅限 approval", async () => {
    const user = userEvent.setup();
    const onResolve = vi.fn().mockResolvedValue(undefined);
    const setAnswer = vi.fn();

    const { rerender } = render(
      <InlineInteraction
        interaction={{
          kind: "approval",
          data: {
            id: "appr-kbd-1",
            tool: "bash",
            args: '{"command":"rm -rf build"}',
          },
        }}
        answer=""
        setAnswer={setAnswer}
        onResolve={onResolve}
      />,
    );

    const rejectBtn = screen.getByRole("button", { name: /拒绝|Reject/i });
    rejectBtn.focus();
    await user.keyboard("{Enter}");

    await waitFor(() => {
      expect(onResolve).toHaveBeenCalledTimes(1);
    });
    expect(onResolve).toHaveBeenCalledWith({ approved: false });

    onResolve.mockClear();
    rerender(
      <InlineInteraction
        interaction={{
          kind: "question",
          data: {
            id: "q-kbd-1",
            question: "选择目标环境？",
            options: ["dev", "prod"],
          },
        }}
        answer=""
        setAnswer={setAnswer}
        onResolve={onResolve}
      />,
    );
    fireEvent.keyDown(window, { key: "Escape" });
    expect(onResolve).not.toHaveBeenCalled();
  });

  it("MessageRow 在 collapseTiming 为 manual 时不自动折叠过程，且能从 steps 兜底提取 turnCheckpointId", () => {
    useUiPrefs.setState({
      workSteps: "standard",
      collapseTiming: "manual",
    });
    const message: UiMessage = {
      id: "msg-manual-collapse",
      role: "assistant",
      content: "已完成修改并跑通验证。",
      streaming: false,
      changedFiles: [{ path: "src/index.ts", status: "M" }],
      steps: [
        {
          id: "step-1",
          tool: "edit_file",
          status: "done",
          summary: "修改 src/index.ts",
          checkpoint_id: "cp-turn-from-step",
        },
      ],
    };

    render(
      <MessageRow
        message={message}
        workspaceId="ws-1"
        conversationId="conv-1"
        onCitation={vi.fn()}
        onRestoreCheckpoint={vi.fn()}
      />,
    );

    // 手动折叠模式下，已完成回答的思考/工作过程摘要应保持展开。
    const toggleBtn = screen.getByRole("button", { expanded: true });
    expect(toggleBtn).toHaveAttribute("aria-expanded", "true");
    // 顶层缺失 turnCheckpointId 时仍可从 steps 兜底恢复撤回按钮。
    expect(screen.getByRole("button", { name: "撤回本轮全部改动" })).toBeInTheDocument();
  });

  it("conversationBridge 在事件消费后不再拉回旧会话，且运行中带图发送被 toast 拦截", async () => {
    vi.spyOn(api, "conversations").mockResolvedValue([]);
    const msgSpy = vi.spyOn(api, "messages").mockResolvedValue([]);
    vi.spyOn(api, "conversationStatus").mockResolvedValue({
      running: false,
      finished: false,
      last_seq: 0,
      pending_interactions: [],
    });
    vi.spyOn(api, "uploadChatAttachment").mockResolvedValue({
      id: "att-1",
      name: "demo.png",
      mime_type: "image/png",
      size_bytes: 120,
      url: "/api/workspaces/ws-br/attachments/att-1",
    });

    const { result } = renderHook(() => useChatSession("ws-br"), {
      wrapper: createWrapper(),
    });

    // 通过外部桥接事件切入 conv-bridge-1 时，必须同步消费模块级 pending。
    act(() => {
      requestConversation("ws-br", "conv-bridge-1");
    });
    await waitFor(() => {
      expect(result.current.conversationId).toBe("conv-bridge-1");
    });

    // 重置为新会话并模拟一次运行中的流；流结束后不应被遗留 pending 拉回 conv-bridge-1。
    act(() => {
      result.current.startNewSession();
    });
    expect(result.current.conversationId).toBeNull();

    let releaseStream!: () => void;
    const gate = new Promise<void>((resolve) => {
      releaseStream = resolve;
    });
    vi.spyOn(api, "chatStream").mockImplementation(async (_wsId, _body, handlers) => {
      handlers.onMeta?.({
        conversation_id: "conv-new-2",
        citations: [],
        injection_warnings: [],
      });
      await gate;
      handlers.onDone?.({
        conversation_id: "conv-new-2",
        message_id: "msg-done-2",
        citations: [],
        content: "done",
      });
    });

    const followUpSpy = vi.spyOn(api, "followUp");

    await act(async () => {
      const file = new File(["png"], "demo.png", { type: "image/png" });
      await result.current.addImageFiles([file]);
    });
    expect(result.current.attachments).toHaveLength(1);

    let streamPromise!: Promise<void>;
    act(() => {
      streamPromise = result.current.send("首轮文本");
    });
    await waitFor(() => {
      expect(result.current.pending).toBe(true);
      expect(result.current.conversationId).toBe("conv-new-2");
    });

    // 重新挂上一张图片，在 pending 状态通过胶囊/带图模式尝试发送，应被拦截而非悄悄丢图发送。
    await act(async () => {
      const file2 = new File(["png2"], "demo2.png", { type: "image/png" });
      await result.current.addImageFiles([file2]);
    });
    await act(async () => {
      await result.current.send("追问文字", { includeAttachments: true });
    });
    expect(followUpSpy).not.toHaveBeenCalled();

    await act(async () => {
      releaseStream();
      await streamPromise;
    });
    // pending 清空触发 effect 重跑后，仍停留在 conv-new-2，不会退回 conv-bridge-1。
    expect(result.current.conversationId).toBe("conv-new-2");
    expect(msgSpy).toHaveBeenCalledTimes(1);
  });

  it("shortcuts 支持字面 + 号组合键格式化与事件匹配", () => {
    expect(formatCombo("Ctrl++")).toBe("Ctrl + +");
    const bindings: ShortcutBindings = { fontIncrease: "Ctrl++" };
    const event = new KeyboardEvent("keydown", { key: "+", ctrlKey: true });
    expect(matchShortcut(event, bindings)).toBe("fontIncrease");
  });

  it("StatusPopover 统计工具集时过滤内部的 thinking 与 text 展示步骤", () => {
    const steps: ChatStep[] = [
      { id: "s1", tool: "thinking", kind: "reasoning", status: "done", text: "思考中" },
      { id: "s2", tool: "text", kind: "text", status: "done", text: "过渡说明" },
      { id: "s3", tool: "read_file", status: "done", summary: "app.py" },
    ];
    render(
      <StatusPopover
        changes={[]}
        branch="main"
        steps={steps}
        tests={[]}
        servers={[]}
        onOpenChange={vi.fn()}
        onOpenTests={vi.fn()}
      />,
    );
    expect(screen.getByText(/read_file/)).toBeInTheDocument();
    expect(screen.queryByText(/thinking/)).not.toBeInTheDocument();
  });

  it("H8 #1：未命中 activeConv 的已存在会话不发全局模型覆盖，命中已绑定会话时不混拼 cachedAi", async () => {
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    client.setQueryData(["ai-config"], {
      llm: {
        profile_id: "prof-global",
        provider: "openai",
        model: "gpt-5",
        thinking_level: "high",
      },
    });
    client.setQueryData(["conversations", "ws-h8", "", 50], [
      {
        id: "conv-bound",
        title: "已绑定会话",
        created_at: "2026-12-01T00:00:00Z",
        updated_at: "2026-12-01T00:00:00Z",
        model_profile_id: "",
        model_provider: "anthropic",
        model_id: "claude-sonnet-4-5",
        thinking_level: "",
      },
    ]);

    vi.spyOn(api, "conversations").mockResolvedValue([
      {
        id: "conv-bound",
        title: "已绑定会话",
        created_at: "2026-12-01T00:00:00Z",
        updated_at: "2026-12-01T00:00:00Z",
        model_profile_id: "",
        model_provider: "anthropic",
        model_id: "claude-sonnet-4-5",
        thinking_level: "" as never,
      },
    ]);
    vi.spyOn(api, "messages").mockResolvedValue([]);
    vi.spyOn(api, "conversationStatus").mockResolvedValue({
      running: false,
      finished: false,
      last_seq: 0,
      pending_interactions: [],
    });
    const sentPayloads: Array<Record<string, unknown>> = [];
    vi.spyOn(api, "chatStream").mockImplementation(async (_ws, payload, handlers) => {
      sentPayloads.push(payload as unknown as Record<string, unknown>);
      handlers.onDone?.({
        conversation_id: String(payload.conversation_id ?? "new"),
        message_id: "m-done",
        citations: [],
        content: "ok",
      });
    });

    const wrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    );
    const { result } = renderHook(() => useChatSession("ws-h8"), { wrapper });

    // 1. 打开未命中列表缓存的 conv-uncached（如超过前50条/归档）：不得下发全局 gpt-5
    await act(async () => {
      await result.current.openConversation("conv-uncached");
    });
    await act(async () => {
      await result.current.send("hi uncached");
    });
    expect(sentPayloads[0].model).toBeUndefined();
    expect(sentPayloads[0].profile_id).toBeUndefined();
    expect(sentPayloads[0].thinking_level).toBeUndefined();

    // 2. 打开已绑定 claude-sonnet-4-5 但未配 profile_id/thinking_level 的 conv-bound：不得混拼全局 prof-global / high
    await act(async () => {
      await result.current.openConversation("conv-bound");
    });
    await act(async () => {
      await result.current.send("hi bound");
    });
    expect(sentPayloads[1].provider).toBe("anthropic");
    expect(sentPayloads[1].model).toBe("claude-sonnet-4-5");
    expect(sentPayloads[1].profile_id).toBeUndefined();
    expect(sentPayloads[1].thinking_level).toBeUndefined();
  });

  it("H8 #3：运行中会话刷新重连时将占位助手气泡插在 active_user_message_id 之后而非 User2 末尾", async () => {
    vi.spyOn(api, "conversations").mockResolvedValue([]);
    vi.spyOn(api, "messages").mockResolvedValue([
      {
        id: "user-1",
        role: "user",
        content: "第一问",
        citations: [],
        steps: [],
        todos: [],
        created_at: "2026-12-01T00:00:00Z",
      },
      {
        id: "user-2",
        role: "user",
        content: "追问",
        citations: [],
        steps: [],
        todos: [],
        created_at: "2026-12-01T00:00:05Z",
      },
    ]);
    vi.spyOn(api, "conversationStatus").mockResolvedValue({
      running: true,
      finished: false,
      last_seq: 3,
      active_turn_start_seq: 1,
      active_user_message_id: "user-1",
      pending_interactions: [],
    });
    vi.spyOn(api, "reconnectConversationStream").mockImplementation(async (_ws, _cid, handlers) => {
      handlers.onDelta?.("turn1 answer");
    });

    const { result } = renderHook(() => useChatSession("ws-reconnect"), {
      wrapper: createWrapper(),
    });
    await act(async () => {
      await result.current.openConversation("conv-running");
    });

    await waitFor(() => {
      expect(result.current.messages).toHaveLength(3);
    });
    expect(result.current.messages.map((m) => m.role)).toEqual(["user", "assistant", "user"]);
    expect(result.current.messages[1].content).toContain("turn1 answer");
  });

  it("P2 #18 & P1 #10a：SecuritySection 全局允许禁用开关，ComposerSeat 斜杠菜单不再含 image", async () => {
    vi.spyOn(api, "execTrust").mockResolvedValue({
      trusted: false,
      global_allow: true,
    });
    vi.spyOn(api, "sandboxStatus").mockResolvedValue({
      mode: "subprocess",
      full: false,
      enforcement: "partial",
      reason: "subprocess mode",
      warning: "宿主机模式",
      can_switch: true,
      docker_available: false,
      docker_reason: "docker unavailable",
    });
    vi.spyOn(api, "fsRoots").mockResolvedValue([]);
    vi.spyOn(api, "fsList").mockResolvedValue({
      path: "",
      parent: null,
      entries: [],
      truncated: false,
      trusted: false,
      can_browse_all: true,
      is_fs_root: false,
    });

    render(<SecuritySection workspaceId="ws-sec" />, { wrapper: createWrapper() });
    const toggle = await screen.findByRole("switch");
    expect(toggle).toBeDisabled();

    const onInputChange = vi.fn();
    render(
      <ComposerSeat
        input="/ima"
        composerRef={{ current: null }}
        onInputChange={onInputChange}
        pending={false}
        hasIndex={false}
        hasConversation={false}
        sendBehavior="queue"
        queued={[]}
        removeQueued={vi.fn()}
        menu={{
          kind: "command",
          query: "ima",
          scope: "slash",
        }}
        setMenu={vi.fn()}
        menuIndex={0}
        setMenuIndex={vi.fn()}
        menuListRef={{ current: null }}
        menuOptions={[{ id: "image", label: "/image", description: "上传图片" }]}
        menuTotal={1}
        addMenuSkills={[]}
        onInsertCommand={vi.fn()}
        onPickSkill={vi.fn()}
        onPickFile={vi.fn()}
        onOpenSkillDetail={vi.fn()}
        onSend={vi.fn()}
        onSendPlain={vi.fn()}
        onInterject={vi.fn()}
        onStop={vi.fn()}
        promptDialog={null}
        onPromptDialogChange={vi.fn()}
        onSubmitPrompt={vi.fn()}
        usedPct={0}
        modelLabel="gpt-5"
        onOpenContext={vi.fn()}
        onOpenModelSettings={vi.fn()}
      />,
      { wrapper: createWrapper() },
    );

    // 斜杠菜单已精简（见 563397a）：image 仅保留在加号菜单，输入 /ima 不再弹出图片命令。
    await waitFor(() => {
      expect(screen.queryByText("image")).toBeNull();
    });
    expect(screen.queryByText("/image")).toBeNull();
    expect(onInputChange).not.toHaveBeenCalled();
    expect(useConsoleStore.getState().byWorkspace).toBeDefined();
  });

  it("R1 回归：ModelDirectorySection 内联编辑 Esc 不提交，Enter 后紧接 blur 仅提交一次", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "modelEntries").mockResolvedValue([
      {
        id: "1",
        provider_id: "deepseek",
        model_id: "deepseek-chat",
        display_name: "DeepSeek Chat",
        modality: "chat",
        context_tokens: 128000,
        max_output_tokens: 8192,
        enabled: true,
        source: "custom",
      },
    ]);
    const upsertSpy = vi.spyOn(api, "upsertModels").mockResolvedValue([
      {
        id: "2",
        provider_id: "deepseek",
        model_id: "deepseek-v4",
        display_name: "DeepSeek Chat",
        modality: "chat",
        context_tokens: 128000,
        max_output_tokens: 8192,
        enabled: true,
        source: "custom",
      },
    ]);
    const deleteSpy = vi.spyOn(api, "deleteModelEntry").mockResolvedValue(undefined);

    render(
      <ModelDirectorySection
        provider={{
          id: "deepseek",
          label: "DeepSeek",
          description: "",
          base_url: "https://api.deepseek.com/v1",
          docs_url: "",
          default_model: "deepseek-chat",
          requires_key: true,
          supports_dimensions: false,
          custom: false,
          env_keys: ["DEEPSEEK_API_KEY"],
          models: [],
        }}
        activeModel="deepseek-chat"
        onPickActive={vi.fn()}
      />,
      { wrapper: createWrapper() },
    );

    const modelIdInput = await screen.findByDisplayValue("deepseek-chat");
    await user.click(modelIdInput);
    await user.clear(modelIdInput);
    await user.type(modelIdInput, "should-cancel");
    await user.keyboard("{Escape}");
    expect(upsertSpy).not.toHaveBeenCalled();
    expect(deleteSpy).not.toHaveBeenCalled();

    await user.click(modelIdInput);
    await user.clear(modelIdInput);
    await user.type(modelIdInput, "deepseek-v4");
    await user.keyboard("{Enter}");
    fireEvent.blur(modelIdInput);

    await waitFor(() => {
      expect(upsertSpy).toHaveBeenCalledTimes(1);
    });
    expect(deleteSpy).toHaveBeenCalledTimes(1);
  });

  it("F3 & L7-1 回归：loadEarlier 在途中切会话/新建会话立即复位，statusAfter 刷新清除旧审批卡", async () => {
    let resolveOlder: ((v: unknown[]) => void) | null = null;
    vi.spyOn(api, "messages")
      .mockResolvedValueOnce(
        Array.from({ length: 50 }, (_, idx) => ({
          id: `m-${idx}`,
          role: idx % 2 === 0 ? "user" : "assistant",
          content: `msg-${idx}`,
          created_at: "2026-12-01T00:00:00Z",
          attachments: [],
          citations: [],
          meta: null,
        })),
      )
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            resolveOlder = resolve as (v: unknown[]) => void;
          }),
      );
    vi.spyOn(api, "conversationStatus")
      .mockResolvedValueOnce({
        running: true,
        active_turn_start_seq: 1,
        active_user_message_id: "m-48",
        pending_interactions: [
          {
            id: "appr-stale",
            kind: "approval",
            tool: "bash",
            args: "{}",
          },
        ],
      } as unknown as Awaited<ReturnType<typeof api.conversationStatus>>)
      .mockResolvedValueOnce({
        running: true,
        active_turn_start_seq: 1,
        active_user_message_id: "m-48",
        pending_interactions: [],
      } as unknown as Awaited<ReturnType<typeof api.conversationStatus>>);
    vi.spyOn(api, "reconnectConversationStream").mockResolvedValue(undefined);

    const { result } = renderHook(() => useChatSession("ws-f3"), {
      wrapper: createWrapper(),
    });

    await act(async () => {
      await result.current.openConversation("conv-running");
    });
    // L7-1：statusAfter 清空了旧 pending_interactions，即使运行中且 turn_seq 未变也不闪现旧卡片
    expect(result.current.interaction).toBeNull();

    // 发起 loadEarlier 后在未返回时切新会话，loadingEarlier 必须立刻复位为 false
    act(() => {
      void result.current.loadEarlier();
    });
    expect(result.current.loadingEarlier).toBe(true);

    act(() => {
      result.current.startNewSession();
    });
    expect(result.current.loadingEarlier).toBe(false);

    // 迟到的旧响应落回后不得再阻塞
    await act(async () => {
      resolveOlder?.([]);
    });
    expect(result.current.loadingEarlier).toBe(false);
  });

  it("F4 回归：ModelDirectorySection 后端提交报错后再次聚焦同值 Enter 仍可重试", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "modelEntries").mockResolvedValue([
      {
        id: "1",
        provider_id: "deepseek",
        model_id: "deepseek-chat",
        display_name: "DeepSeek Chat",
        modality: "chat",
        context_tokens: 128000,
        max_output_tokens: 8192,
        enabled: true,
        source: "custom",
      },
    ]);
    const upsertSpy = vi.spyOn(api, "upsertModels").mockRejectedValue(new Error("network fail"));

    render(
      <ModelDirectorySection
        provider={{
          id: "deepseek",
          label: "DeepSeek",
          description: "",
          base_url: "https://api.deepseek.com/v1",
          docs_url: "",
          default_model: "deepseek-chat",
          requires_key: true,
          supports_dimensions: false,
          custom: false,
          env_keys: ["DEEPSEEK_API_KEY"],
          models: [],
        }}
        activeModel="deepseek-chat"
        onPickActive={vi.fn()}
      />,
      { wrapper: createWrapper() },
    );

    const nameInput = await screen.findByDisplayValue("DeepSeek Chat");
    await user.click(nameInput);
    await user.clear(nameInput);
    await user.type(nameInput, "Retry Name");
    await user.keyboard("{Enter}");

    await waitFor(() => {
      expect(upsertSpy).toHaveBeenCalledTimes(1);
    });

    // 后端报错导致 value 仍停留在 "DeepSeek Chat"，重新聚焦同值 "Retry Name" 回车仍需触发重试
    await user.click(nameInput);
    await user.clear(nameInput);
    await user.type(nameInput, "Retry Name");
    await user.keyboard("{Enter}");

    await waitFor(() => {
      expect(upsertSpy).toHaveBeenCalledTimes(2);
    });
  });

  it("L6 回归：ComposerSeat 输入 /image 帮我看图 时斜杠菜单不再提供图片命令，正文保持原样", async () => {
    const onInputChange = vi.fn();

    render(
      <ComposerSeat
        input="/image 帮我看图"
        composerRef={{ current: null }}
        onInputChange={onInputChange}
        pending={false}
        hasIndex={false}
        hasConversation={false}
        sendBehavior="queue"
        queued={[]}
        removeQueued={vi.fn()}
        menu={{
          kind: "command",
          query: "image",
          scope: "slash",
        }}
        setMenu={vi.fn()}
        menuIndex={0}
        setMenuIndex={vi.fn()}
        menuListRef={{ current: null }}
        menuOptions={[{ id: "image", label: "/image", description: "上传图片" }]}
        menuTotal={1}
        addMenuSkills={[]}
        onInsertCommand={vi.fn()}
        onPickSkill={vi.fn()}
        onPickFile={vi.fn()}
        onOpenSkillDetail={vi.fn()}
        onSend={vi.fn()}
        onSendPlain={vi.fn()}
        onInterject={vi.fn()}
        onStop={vi.fn()}
        promptDialog={null}
        onPromptDialogChange={vi.fn()}
        onSubmitPrompt={vi.fn()}
        usedPct={0}
        modelLabel="gpt-5"
        onOpenContext={vi.fn()}
        onOpenModelSettings={vi.fn()}
      />,
      { wrapper: createWrapper() },
    );

    // 斜杠菜单已不含 image（见 563397a），query=image 匹配不到任何命令，
    // 因此不会再出现可点击的图片项，也不会改写输入框正文。
    await waitFor(() => {
      expect(screen.queryByText("image")).toBeNull();
    });
    expect(onInputChange).not.toHaveBeenCalled();
  });
});
