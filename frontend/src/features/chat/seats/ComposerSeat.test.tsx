import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, renderHook, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useLocaleStore } from "@/i18n";
import { api } from "@/lib/api";
import { useIsolationModeStore } from "@/store/isolationMode";

import { useChatSession } from "../useChatSession";
import { ComposerSeat } from "./ComposerSeat";

beforeEach(() => {
  useLocaleStore.setState({ locale: "zh" });
  useIsolationModeStore.setState({ enabled: false });
});

afterEach(() => {
  vi.restoreAllMocks();
});

function renderSeat(overrides: {
  input?: string;
  onInputChange?: (value: string, caret: number) => void;
  removeQueued?: (id: string) => void;
  onSendPlain?: () => void;
  onSend?: () => void;
  onInterject?: () => void;
  onStop?: () => void;
  pending?: boolean;
  hasIndex?: boolean;
  activeMode?: { type: "plan" | "goal" | "skill"; name?: string } | null;
  onClearMode?: () => void;
  requireIsolation?: boolean;
  onToggleIsolation?: () => void;
} = {}) {
  return render(
    <ComposerSeat
      input={overrides.input ?? "写个测试"}
      composerRef={{ current: null }}
      onInputChange={overrides.onInputChange ?? vi.fn()}
      pending={overrides.pending ?? false}
      hasIndex={overrides.hasIndex ?? true}
      hasConversation
      sendBehavior="queue"
      queued={[
        { id: "q1", text: "排队中的消息", workspaceId: "w1", conversationId: "c1" },
      ]}
      removeQueued={overrides.removeQueued ?? vi.fn()}
      menu={null}
      setMenu={vi.fn()}
      menuIndex={0}
      setMenuIndex={vi.fn()}
      menuListRef={{ current: null }}
      menuOptions={[]}
      menuTotal={0}
      addMenuSkills={[]}
      onInsertCommand={vi.fn()}
      onPickSkill={vi.fn()}
      onPickFile={vi.fn()}
      onOpenSkillDetail={vi.fn()}
      onSend={overrides.onSend ?? vi.fn()}
      onSendPlain={overrides.onSendPlain ?? vi.fn()}
      onInterject={overrides.onInterject ?? vi.fn()}
      onStop={overrides.onStop ?? vi.fn()}
      requireIsolation={overrides.requireIsolation}
      onToggleIsolation={overrides.onToggleIsolation}
      promptDialog={null}
      onPromptDialogChange={vi.fn()}
      onSubmitPrompt={vi.fn()}
      usedPct={12.3}
      modelLabel={undefined}
      onOpenContext={vi.fn()}
      onOpenModelSettings={vi.fn()}
      activeMode={overrides.activeMode}
      onClearMode={overrides.onClearMode}
    />,
  );
}

describe("ComposerSeat", () => {
  it("渲染排队消息，移除走 removeQueued 回调", async () => {
    const user = userEvent.setup();
    const removeQueued = vi.fn();
    renderSeat({ removeQueued });

    expect(screen.getByTestId("queued-message")).toHaveTextContent("排队中的消息");
    await user.click(screen.getByRole("button", { name: "移除排队消息" }));
    expect(removeQueued).toHaveBeenCalledWith("q1");
  });

  it("输入变化回调 onInputChange（值 + 光标位），发送按钮走 onSendPlain", async () => {
    const user = userEvent.setup();
    const onInputChange = vi.fn();
    const onSendPlain = vi.fn();
    const onSend = vi.fn();
    renderSeat({ onInputChange, onSendPlain, onSend });

    const textarea = screen.getByPlaceholderText(
      "描述你想要构建的内容，/ 调用指令，@ 文件或对话",
    );
    fireEvent.change(textarea, { target: { value: "新输入" } });
    expect(onInputChange).toHaveBeenCalledWith("新输入", expect.any(Number));

    await user.click(screen.getByRole("button", { name: "发送" }));
    expect(onSendPlain).toHaveBeenCalledTimes(1);
    expect(onSend).not.toHaveBeenCalled();
  });

  it("空闲状态净化：不渲染多余的常驻 goal/plan 按钮", () => {
    renderSeat({ activeMode: null });

    // 没有激活时，不展示任何胶囊，也不存在常驻切换条
    expect(screen.queryByTestId("composer-mode-chip")).toBeNull();
    expect(screen.queryByRole("button", { name: "计划" })).toBeNull();
  });

  it("未建索引（hasIndex=false）时仍允许输入与发送消息", async () => {
    const user = userEvent.setup();
    const onSendPlain = vi.fn();
    renderSeat({ hasIndex: false, input: "直接用 grep 帮我定位", onSendPlain });

    const textarea = screen.getByPlaceholderText(
      "描述你想要构建的内容，/ 调用指令，@ 文件或对话",
    );
    expect(textarea).not.toBeDisabled();

    const sendBtn = screen.getByRole("button", { name: "发送" });
    expect(sendBtn).not.toBeDisabled();
    await user.click(sendBtn);
    expect(onSendPlain).toHaveBeenCalledTimes(1);
  });

  it("激活命令时渲染内联胶囊（无删除叉），按两次退格键触发 onClearMode", async () => {
    const user = userEvent.setup();
    const onClearMode = vi.fn();
    renderSeat({
      activeMode: { type: "plan" },
      onClearMode,
      input: "",
    });

    const chip = screen.getByTestId("composer-mode-chip");
    expect(chip).toHaveTextContent("plan");

    // 不再渲染独立的删除叉叉按钮
    expect(screen.queryByRole("button", { name: "移除模式" })).toBeNull();

    // 第一次按退格键：待删除预备态，尚未清除
    const textarea = screen.getByRole("textbox");
    await user.click(textarea);
    await user.keyboard("{Backspace}");
    expect(onClearMode).not.toHaveBeenCalled();

    // 第二次按退格键：连按触发删除
    await user.keyboard("{Backspace}");
    expect(onClearMode).toHaveBeenCalledTimes(1);
  });

  it("运行中无字显示暂停按钮，点击走 onStop；有字显示排队与插话按钮，Ctrl+Enter 走 onInterject", async () => {
    const user = userEvent.setup();
    const onStop = vi.fn();
    const onSend = vi.fn();
    const onInterject = vi.fn();

    // 1. pending 且无字 -> 仅显示暂停/停止按钮
    const { rerender } = renderSeat({
      pending: true,
      input: "",
      onStop,
      onSend,
      onInterject,
    });
    const stopBtn = screen.getByRole("button", { name: "停止生成" });
    expect(stopBtn).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "发送" })).toBeNull();
    await user.click(stopBtn);
    expect(onStop).toHaveBeenCalledTimes(1);

    // 2. pending 且有字 -> 显示排队发送箭头与插话按钮
    rerender(
      <ComposerSeat
        input="排队提问"
        composerRef={{ current: null }}
        onInputChange={vi.fn()}
        pending={true}
        hasIndex
        hasConversation
        sendBehavior="queue"
        queued={[]}
        removeQueued={vi.fn()}
        menu={null}
        setMenu={vi.fn()}
        menuIndex={0}
        setMenuIndex={vi.fn()}
        menuListRef={{ current: null }}
        menuOptions={[]}
        menuTotal={0}
        addMenuSkills={[]}
        onInsertCommand={vi.fn()}
        onPickSkill={vi.fn()}
        onPickFile={vi.fn()}
        onOpenSkillDetail={vi.fn()}
        onSend={onSend}
        onSendPlain={vi.fn()}
        onInterject={onInterject}
        onStop={onStop}
        promptDialog={null}
        onPromptDialogChange={vi.fn()}
        onSubmitPrompt={vi.fn()}
        usedPct={12.3}
        modelLabel={undefined}
        onOpenContext={vi.fn()}
        onOpenModelSettings={vi.fn()}
      />,
    );
    expect(screen.queryByRole("button", { name: "停止生成" })).toBeNull();
    const queueBtn = screen.getByRole("button", { name: "排队" });
    expect(queueBtn).toBeInTheDocument();
    await user.click(queueBtn);
    expect(onSend).toHaveBeenCalledTimes(1);

    const interjectBtn = screen.getByRole("button", { name: "插话" });
    await user.click(interjectBtn);
    expect(onInterject).toHaveBeenCalledTimes(1);

    const textarea = screen.getByRole("textbox");
    fireEvent.keyDown(textarea, { key: "Enter", ctrlKey: true });
    expect(onInterject).toHaveBeenCalledTimes(2);
  });

  it("强隔离开关（requireIsolation）严格通过 props 控制显隐、状态与切换回调", async () => {
    const user = userEvent.setup();
    const onToggleIsolation = vi.fn();

    // 未传入 onToggleIsolation 时不渲染
    const { rerender } = renderSeat();
    expect(screen.queryByTestId("isolation-toggle")).toBeNull();

    // 传入后按 requireIsolation 渲染 aria-pressed，点击调用 onToggleIsolation
    rerender(
      <ComposerSeat
        input=""
        composerRef={{ current: null }}
        onInputChange={vi.fn()}
        pending={false}
        hasIndex
        hasConversation={false}
        sendBehavior="queue"
        queued={[]}
        removeQueued={vi.fn()}
        menu={null}
        setMenu={vi.fn()}
        menuIndex={0}
        setMenuIndex={vi.fn()}
        menuListRef={{ current: null }}
        menuOptions={[]}
        menuTotal={0}
        addMenuSkills={[]}
        onInsertCommand={vi.fn()}
        onPickSkill={vi.fn()}
        onPickFile={vi.fn()}
        onOpenSkillDetail={vi.fn()}
        onSend={vi.fn()}
        onSendPlain={vi.fn()}
        onInterject={vi.fn()}
        onStop={vi.fn()}
        requireIsolation={false}
        onToggleIsolation={onToggleIsolation}
        promptDialog={null}
        onPromptDialogChange={vi.fn()}
        onSubmitPrompt={vi.fn()}
        usedPct={0}
        modelLabel={undefined}
        onOpenContext={vi.fn()}
        onOpenModelSettings={vi.fn()}
      />,
    );

    const btn = screen.getByRole("button", { name: "容器强隔离" });
    expect(btn).toHaveAttribute("aria-pressed", "false");
    await user.click(btn);
    expect(onToggleIsolation).toHaveBeenCalledTimes(1);

    rerender(
      <ComposerSeat
        input=""
        composerRef={{ current: null }}
        onInputChange={vi.fn()}
        pending={false}
        hasIndex
        hasConversation={false}
        sendBehavior="queue"
        queued={[]}
        removeQueued={vi.fn()}
        menu={null}
        setMenu={vi.fn()}
        menuIndex={0}
        setMenuIndex={vi.fn()}
        menuListRef={{ current: null }}
        menuOptions={[]}
        menuTotal={0}
        addMenuSkills={[]}
        onInsertCommand={vi.fn()}
        onPickSkill={vi.fn()}
        onPickFile={vi.fn()}
        onOpenSkillDetail={vi.fn()}
        onSend={vi.fn()}
        onSendPlain={vi.fn()}
        onInterject={vi.fn()}
        onStop={vi.fn()}
        requireIsolation={true}
        onToggleIsolation={onToggleIsolation}
        promptDialog={null}
        onPromptDialogChange={vi.fn()}
        onSubmitPrompt={vi.fn()}
        usedPct={0}
        modelLabel={undefined}
        onOpenContext={vi.fn()}
        onOpenModelSettings={vi.fn()}
      />,
    );
    expect(screen.getByRole("button", { name: "容器强隔离" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });
});

describe("useIsolationModeStore & useChatSession require_isolation 联动", () => {
  it("开启强隔离开关后调用 send，向 api.chatStream 透传 require_isolation=true", async () => {
    vi.spyOn(api, "conversations").mockResolvedValue([]);
    const streamSpy = vi
      .spyOn(api, "chatStream")
      .mockImplementation(async (_wsId, _body, handlers) => {
        handlers.onDone?.({
          conversation_id: "conv-iso-1",
          message_id: "m-iso-1",
          citations: [],
          content: "ok",
        });
      });

    const client = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: 0 } },
    });
    const wrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    );

    const { result } = renderHook(() => useChatSession("ws-1"), { wrapper });

    await act(async () => {
      await result.current.send("普通模式消息");
    });
    expect(streamSpy).toHaveBeenLastCalledWith(
      "ws-1",
      expect.objectContaining({
        message: "普通模式消息",
        require_isolation: false,
      }),
      expect.any(Object),
    );

    act(() => {
      useIsolationModeStore.getState().toggle();
    });
    expect(useIsolationModeStore.getState().enabled).toBe(true);

    await act(async () => {
      await result.current.send("隔离模式消息");
    });
    expect(streamSpy).toHaveBeenLastCalledWith(
      "ws-1",
      expect.objectContaining({
        message: "隔离模式消息",
        require_isolation: true,
      }),
      expect.any(Object),
    );
  });
});
