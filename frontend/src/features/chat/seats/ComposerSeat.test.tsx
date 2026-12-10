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

  it("激活技能标签时输入框保持全宽，并按标签宽度设置首行 text-indent 避让", () => {
    const rectSpy = vi
      .spyOn(HTMLElement.prototype, "getBoundingClientRect")
      .mockImplementation(function (this: HTMLElement) {
        if (this.dataset.testid === "composer-mode-chip") {
          return {
            width: 96,
            height: 22,
            top: 0,
            left: 0,
            bottom: 22,
            right: 96,
            x: 0,
            y: 0,
            toJSON: () => ({}),
          } as DOMRect;
        }
        return {
          width: 0,
          height: 0,
          top: 0,
          left: 0,
          bottom: 0,
          right: 0,
          x: 0,
          y: 0,
          toJSON: () => ({}),
        } as DOMRect;
      });

    try {
      renderSeat({
        activeMode: { type: "skill", name: "orca-cli" },
        input: "继续输入需求",
      });

      const chip = screen.getByTestId("composer-mode-chip");
      expect(chip).toHaveTextContent("orca-cli");
      const textarea = screen.getByRole("textbox");
      expect(textarea).toHaveClass("w-full");
      expect(textarea.style.textIndent).toBe("102px");
    } finally {
      rectSpy.mockRestore();
    }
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

  it("渲染「后续消息」托盘并支持折叠、提升插话、内联编辑保存与删除", async () => {
    const user = userEvent.setup();
    const removeQueued = vi.fn();
    const onEditQueued = vi.fn();
    const onPromoteQueued = vi.fn();

    render(
      <ComposerSeat
        input=""
        composerRef={{ current: null }}
        onInputChange={vi.fn()}
        pending
        hasIndex
        hasConversation
        sendBehavior="queue"
        queued={[
          { id: "q1", text: "第一条后续指令", workspaceId: "w1", conversationId: "c1" },
          { id: "q2", text: "第二条后续指令", workspaceId: "w1", conversationId: "c1" },
        ]}
        removeQueued={removeQueued}
        onEditQueued={onEditQueued}
        onPromoteQueued={onPromoteQueued}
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
        promptDialog={null}
        onPromptDialogChange={vi.fn()}
        onSubmitPrompt={vi.fn()}
        usedPct={12.3}
        modelLabel={undefined}
        onOpenContext={vi.fn()}
        onOpenModelSettings={vi.fn()}
      />,
    );

    const tray = screen.getByTestId("queued-tray");
    expect(tray).toHaveTextContent("后续消息");
    expect(screen.getByTestId("queued-count")).toHaveTextContent("2");
    expect(tray).toHaveTextContent("当前任务完成后自动发送");

    // 提升第一条为立即插话
    const promoteBtns = screen.getAllByRole("button", { name: "立即插话" });
    await user.click(promoteBtns[0]);
    expect(onPromoteQueued).toHaveBeenCalledWith("q1");

    // 内联编辑第二条后保存
    const editBtns = screen.getAllByRole("button", { name: "编辑后续消息" });
    await user.click(editBtns[1]);
    const editInput = screen.getByDisplayValue("第二条后续指令");
    await user.clear(editInput);
    await user.type(editInput, "改后的后续指令");
    await user.click(screen.getByRole("button", { name: "保存" }));
    expect(onEditQueued).toHaveBeenCalledWith("q2", "改后的后续指令");

    // 删除第一条
    const removeBtns = screen.getAllByRole("button", { name: "移除排队消息" });
    await user.click(removeBtns[0]);
    expect(removeQueued).toHaveBeenCalledWith("q1");

    // 折叠与展开托盘
    await user.click(screen.getByTestId("queued-tray-toggle"));
    expect(screen.queryByTestId("queued-message")).toBeNull();
    await user.click(screen.getByTestId("queued-tray-toggle"));
    expect(screen.getAllByTestId("queued-message")).toHaveLength(2);
  });

  it("sendBehavior 为 interject 时将「插话」设为主按钮且 Enter 默认触发插话", async () => {
    const onSend = vi.fn();
    const onInterject = vi.fn();
    render(
      <ComposerSeat
        input="立即纠正方向"
        composerRef={{ current: null }}
        onInputChange={vi.fn()}
        pending
        hasIndex
        hasConversation
        sendBehavior="interject"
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
        onStop={vi.fn()}
        promptDialog={null}
        onPromptDialogChange={vi.fn()}
        onSubmitPrompt={vi.fn()}
        usedPct={12.3}
        modelLabel={undefined}
        onOpenContext={vi.fn()}
        onOpenModelSettings={vi.fn()}
      />,
    );

    const interjectBtn = screen.getByRole("button", { name: "插话" });
    const queueBtn = screen.getByRole("button", { name: "排队" });
    expect(interjectBtn).toHaveAttribute("data-primary", "true");
    expect(queueBtn).toHaveAttribute("data-primary", "false");

    const textarea = screen.getByRole("textbox");
    fireEvent.keyDown(textarea, { key: "Enter" });
    expect(onInterject).toHaveBeenCalledTimes(1);
    fireEvent.keyDown(textarea, { key: "Enter", ctrlKey: true });
    expect(onSend).toHaveBeenCalledTimes(1);
  });

  it("不再在输入框底栏渲染重复的容器强隔离开关，访问权限选择器置于发送按钮旁", () => {
    renderSeat({
      requireIsolation: true,
      onToggleIsolation: vi.fn(),
    });

    expect(screen.queryByTestId("isolation-toggle")).toBeNull();
    expect(screen.queryByRole("button", { name: "容器强隔离" })).toBeNull();

    const approvalBtn = screen.getByRole("button", { name: "访问权限" });
    const sendBtn = screen.getByRole("button", { name: "发送" });
    expect(approvalBtn).toBeInTheDocument();
    expect(approvalBtn.parentElement?.parentElement).toBe(sendBtn.parentElement);
  });

  it("命令面板模型选择器移除多余组计数，并在下拉框内支持按模型独立选择思考强度", async () => {
    const user = userEvent.setup();
    const onSelectModel = vi.fn();
    const onSelectThinkingLevel = vi.fn();
    const onSelectModelThinkingLevel = vi.fn();
    const onRefreshModels = vi.fn();

    render(
      <ComposerSeat
        input=""
        composerRef={{ current: null }}
        onInputChange={vi.fn()}
        pending={false}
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
        onSend={vi.fn()}
        onSendPlain={vi.fn()}
        onInterject={vi.fn()}
        onStop={vi.fn()}
        promptDialog={null}
        onPromptDialogChange={vi.fn()}
        onSubmitPrompt={vi.fn()}
        usedPct={10}
        modelLabel="deepseek-reasoner"
        activeProfileId="p-ds"
        thinkingLevel="medium"
        supportedThinkingLevels={["off", "low", "medium", "high"]}
        onSelectModel={onSelectModel}
        onSelectThinkingLevel={onSelectThinkingLevel}
        onSelectModelThinkingLevel={onSelectModelThinkingLevel}
        onRefreshModels={onRefreshModels}
        registryGroups={[
          {
            profile_id: "p-ds",
            name: "DeepSeek 主力",
            provider: "deepseek",
            base_url: "https://api.deepseek.com/v1",
            protocol: "openai",
            auth_type: "api_key",
            source: "profile",
            configured: true,
            active: true,
            api_key_hint: "sk-•••1",
            thinking_level: "medium",
            live_synced: true,
            models: [
              {
                profile_id: "p-ds",
                profile_name: "DeepSeek 主力",
                provider: "deepseek",
                model_id: "deepseek-chat",
                label: "deepseek-chat",
                base_url: "https://api.deepseek.com/v1",
                protocol: "openai",
                auth_type: "api_key",
                source: "profile",
                configured: true,
                active: false,
                api_key_hint: "sk-•••1",
                thinking_level: "off",
                context_window: 128000,
                max_output_tokens: 8192,
                is_reasoning: false,
                supports_prompt_cache: false,
                supported_thinking_levels: ["off"],
              },
              {
                profile_id: "p-ds",
                profile_name: "DeepSeek 主力",
                provider: "deepseek",
                model_id: "deepseek-reasoner",
                label: "deepseek-reasoner",
                base_url: "https://api.deepseek.com/v1",
                protocol: "openai",
                auth_type: "api_key",
                source: "profile",
                configured: true,
                active: true,
                api_key_hint: "sk-•••1",
                thinking_level: "medium",
                context_window: 128000,
                max_output_tokens: 8192,
                is_reasoning: true,
                supports_prompt_cache: false,
                supported_thinking_levels: ["off", "low", "medium", "high"],
              },
            ],
          },
          {
            profile_id: "p-anth",
            name: "Claude 网关",
            provider: "anthropic",
            base_url: "https://api.anthropic.com",
            protocol: "anthropic",
            auth_type: "api_key",
            source: "env",
            configured: true,
            active: false,
            api_key_hint: "sk-ant-••",
            thinking_level: "high",
            models: [
              {
                profile_id: "p-anth",
                profile_name: "Claude 网关",
                provider: "anthropic",
                model_id: "claude-sonnet-4-5",
                label: "claude-sonnet-4-5",
                base_url: "https://api.anthropic.com",
                protocol: "anthropic",
                auth_type: "api_key",
                source: "env",
                configured: true,
                active: false,
                api_key_hint: "sk-ant-••",
                thinking_level: "high",
                context_window: 200000,
                max_output_tokens: 8192,
                is_reasoning: true,
                supports_prompt_cache: true,
                supported_thinking_levels: ["off", "low", "medium", "high"],
              },
            ],
          },
        ]}
        onOpenContext={vi.fn()}
        onOpenModelSettings={vi.fn()}
      />,
    );

    // 不再渲染外部循环按钮，只在触发按钮内部显示当前思考强度纯文本标识
    expect(screen.queryByTestId("composer-thinking-cycle-btn")).toBeNull();
    expect(screen.getByTestId("composer-active-thinking-badge")).toHaveTextContent("Medium");

    await user.click(screen.getByTestId("composer-model-picker-trigger"));
    const popover = screen.getByTestId("composer-model-picker-popover");
    expect(popover).toHaveTextContent("ENV");
    expect(popover).toHaveTextContent("LIVE");
    expect(popover).not.toHaveTextContent(/↑↓|Shift\+Tab/);

    // 收窄极简模式：打开即自动热刷新一次，且不再显示管理/刷新/配置套餐按钮，模型<=6时不显示搜索框
    expect(onRefreshModels).toHaveBeenCalledTimes(1);
    expect(screen.queryByTestId("composer-model-manage-visibility-btn")).toBeNull();
    expect(screen.queryByTestId("composer-model-refresh-btn")).toBeNull();
    expect(screen.queryByTestId("composer-open-model-settings")).toBeNull();
    expect(screen.queryByTestId("composer-model-search")).toBeNull();

    // 默认不再内联展开思考强度块，行内仅弱化展示当前思考深度
    expect(screen.queryByTestId("composer-thinking-submenu")).toBeNull();
    expect(
      screen.getByTestId("picker-thinking-inline-p-ds-deepseek-reasoner"),
    ).toHaveTextContent("Medium");

    // 点击当前激活模型右侧 > 按钮弹出侧边「思考深度」子菜单，并切换为 high
    await user.click(screen.getByTestId("picker-thinking-toggle-p-ds-deepseek-reasoner"));
    const submenu = screen.getByTestId("composer-thinking-submenu");
    expect(submenu).toHaveTextContent("思考深度");
    expect(
      screen.getByTestId("picker-thinking-p-ds-deepseek-reasoner-medium"),
    ).toHaveAttribute("aria-checked", "true");
    await user.click(screen.getByTestId("picker-thinking-p-ds-deepseek-reasoner-high"));
    expect(onSelectModelThinkingLevel).toHaveBeenCalledWith(
      "p-ds",
      "deepseek",
      "deepseek-reasoner",
      "high",
      true,
    );
    expect(screen.queryByTestId("composer-model-picker-popover")).toBeNull();

    // 15 秒冷却内重新打开不重复触发自动热刷新；
    // 非推理模型 deepseek-chat 无 > 按钮；悬停推理模型 claude-sonnet-4-5 打开侧边子菜单并一步切换
    await user.click(screen.getByTestId("composer-model-picker-trigger"));
    expect(onRefreshModels).toHaveBeenCalledTimes(1);
    expect(screen.queryByTestId("picker-thinking-toggle-p-ds-deepseek-chat")).toBeNull();
    await user.hover(screen.getByTestId("picker-row-p-anth-claude-sonnet-4-5"));
    expect(screen.getByTestId("composer-thinking-submenu")).toBeInTheDocument();
    await user.click(screen.getByTestId("picker-thinking-p-anth-claude-sonnet-4-5-low"));
    expect(onSelectModel).toHaveBeenCalledWith(
      "p-anth",
      "anthropic",
      "claude-sonnet-4-5",
      "low",
    );
  });

  it("支持默认隐藏 visible_in_picker=false 模型，且模型数量超过 6 个时自动展示搜索框", async () => {
    const user = userEvent.setup();
    const onSelectModel = vi.fn();

    const makeExtraModel = (idx: number) => ({
      profile_id: "local-gateway",
      profile_name: "本地网关 (3425)",
      provider: "custom",
      model_id: `workbuddy/extra-model-${idx}`,
      label: `Extra-${idx}`,
      base_url: "http://127.0.0.1:3425/v1",
      protocol: "openai",
      auth_type: "api_key" as const,
      source: "profile" as const,
      configured: true,
      active: false,
      api_key_hint: "ma••ie",
      thinking_level: "off" as const,
      context_window: 128000,
      max_output_tokens: 8192,
      is_reasoning: false,
      supports_prompt_cache: false,
      supported_thinking_levels: ["off" as const],
      visible_in_picker: true,
    });

    render(
      <ComposerSeat
        input=""
        composerRef={{ current: null }}
        onInputChange={vi.fn()}
        pending={false}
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
        onSend={vi.fn()}
        onSendPlain={vi.fn()}
        onInterject={vi.fn()}
        onStop={vi.fn()}
        promptDialog={null}
        onPromptDialogChange={vi.fn()}
        onSubmitPrompt={vi.fn()}
        usedPct={0}
        modelLabel="workbuddy/hy4flash-free"
        activeProfileId="local-gateway"
        onSelectModel={onSelectModel}
        registryGroups={[
          {
            profile_id: "local-gateway",
            name: "本地网关 (3425)",
            provider: "custom",
            base_url: "http://127.0.0.1:3425/v1",
            protocol: "openai",
            auth_type: "api_key",
            source: "profile",
            configured: true,
            active: true,
            api_key_hint: "ma••ie",
            thinking_level: "medium",
            live_synced: true,
            hidden_in_picker: false,
            models: [
              {
                profile_id: "local-gateway",
                profile_name: "本地网关 (3425)",
                provider: "custom",
                model_id: "workbuddy/hy4flash-free",
                label: "Hy4 flash",
                base_url: "http://127.0.0.1:3425/v1",
                protocol: "openai",
                auth_type: "api_key",
                source: "profile",
                configured: true,
                active: true,
                api_key_hint: "ma••ie",
                thinking_level: "medium",
                context_window: 960000,
                max_output_tokens: 64000,
                is_reasoning: true,
                supports_prompt_cache: false,
                supported_thinking_levels: ["off", "low", "medium", "high"],
                visible_in_picker: true,
              },
              {
                profile_id: "local-gateway",
                profile_name: "本地网关 (3425)",
                provider: "custom",
                model_id: "workbuddy/deepseek-v4.1-flash",
                label: "DeepSeek-V4.1-Flash",
                base_url: "http://127.0.0.1:3425/v1",
                protocol: "openai",
                auth_type: "api_key",
                source: "profile",
                configured: true,
                active: false,
                api_key_hint: "ma••ie",
                thinking_level: "medium",
                context_window: 1000000,
                max_output_tokens: 128000,
                is_reasoning: true,
                supports_prompt_cache: false,
                supported_thinking_levels: ["off", "low", "medium", "high"],
                visible_in_picker: false,
              },
              makeExtraModel(1),
              makeExtraModel(2),
              makeExtraModel(3),
              makeExtraModel(4),
              makeExtraModel(5),
              makeExtraModel(6),
            ],
          },
        ]}
        onOpenContext={vi.fn()}
        onOpenModelSettings={vi.fn()}
      />,
    );

    await user.click(screen.getByTestId("composer-model-picker-trigger"));
    expect(
      screen.getByTestId("picker-model-local-gateway-workbuddy/hy4flash-free"),
    ).toBeInTheDocument();
    expect(
      screen.queryByTestId("picker-model-local-gateway-workbuddy/deepseek-v4.1-flash"),
    ).toBeNull();

    // 可见模型数 7 > 6：自动展示搜索框并可过滤后回车切换
    const searchInput = screen.getByTestId("composer-model-search");
    await user.type(searchInput, "extra-model-4");
    expect(screen.queryByTestId("picker-model-local-gateway-workbuddy/hy4flash-free")).toBeNull();
    expect(
      screen.getByTestId("picker-model-local-gateway-workbuddy/extra-model-4"),
    ).toBeInTheDocument();

    await user.keyboard("{Enter}");
    expect(onSelectModel).toHaveBeenCalledWith(
      "local-gateway",
      "custom",
      "workbuddy/extra-model-4",
      "off",
    );
  });

  it("严格按模型真实支持档位渲染：单档模型展示锁定徽标，多档模型只展示接口返回档位", async () => {
    const user = userEvent.setup();
    render(
      <ComposerSeat
        input=""
        composerRef={{ current: null }}
        onInputChange={vi.fn()}
        pending={false}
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
        onSend={vi.fn()}
        onSendPlain={vi.fn()}
        onInterject={vi.fn()}
        onStop={vi.fn()}
        promptDialog={null}
        onPromptDialogChange={vi.fn()}
        onSubmitPrompt={vi.fn()}
        usedPct={0}
        modelLabel="workbuddy/deepseek-v4.1-flash"
        activeProfileId="local-gateway"
        thinkingLevel="high"
        onSelectModel={vi.fn()}
        onSelectModelThinkingLevel={vi.fn()}
        registryGroups={[
          {
            profile_id: "local-gateway",
            name: "本地网关 (3425)",
            provider: "custom",
            base_url: "http://127.0.0.1:3425/v1",
            protocol: "openai",
            auth_type: "api_key",
            source: "profile",
            configured: true,
            active: true,
            api_key_hint: "ma••ie",
            thinking_level: "high",
            live_synced: true,
            models: [
              {
                profile_id: "local-gateway",
                profile_name: "本地网关 (3425)",
                provider: "custom",
                model_id: "workbuddy/hy4flash-free",
                label: "Hy4 flash",
                base_url: "http://127.0.0.1:3425/v1",
                protocol: "openai",
                auth_type: "api_key",
                source: "profile",
                configured: true,
                active: false,
                api_key_hint: "ma••ie",
                thinking_level: "high",
                context_window: 960000,
                max_output_tokens: 64000,
                is_reasoning: true,
                supports_prompt_cache: false,
                supported_thinking_levels: ["high"],
                visible_in_picker: true,
              },
              {
                profile_id: "local-gateway",
                profile_name: "本地网关 (3425)",
                provider: "custom",
                model_id: "workbuddy/deepseek-v4.1-flash",
                label: "DeepSeek-V4.1-Flash",
                base_url: "http://127.0.0.1:3425/v1",
                protocol: "openai",
                auth_type: "api_key",
                source: "profile",
                configured: true,
                active: true,
                api_key_hint: "ma••ie",
                thinking_level: "high",
                context_window: 1000000,
                max_output_tokens: 128000,
                is_reasoning: true,
                supports_prompt_cache: false,
                supported_thinking_levels: ["off", "low", "high", "max"],
                visible_in_picker: true,
              },
            ],
          },
        ]}
        onOpenContext={vi.fn()}
        onOpenModelSettings={vi.fn()}
      />,
    );

    await user.click(screen.getByTestId("composer-model-picker-trigger"));
    expect(
      screen.getByTestId("picker-thinking-fixed-local-gateway-workbuddy/hy4flash-free"),
    ).toHaveTextContent("High");
    expect(
      screen.queryByTestId("picker-thinking-toggle-local-gateway-workbuddy/hy4flash-free"),
    ).toBeNull();

    // 悬停单档锁定模型不弹出侧边子菜单
    await user.hover(
      screen.getByTestId("picker-row-local-gateway-workbuddy/hy4flash-free"),
    );
    expect(screen.queryByTestId("composer-thinking-submenu")).toBeNull();

    // 悬停 deepseek-v4.1-flash 弹出侧边子菜单：仅显示 Off / Low / High / Max，没有 Medium
    await user.hover(
      screen.getByTestId("picker-row-local-gateway-workbuddy/deepseek-v4.1-flash"),
    );
    expect(screen.getByTestId("composer-thinking-submenu")).toBeInTheDocument();
    expect(
      screen.getByTestId("picker-thinking-local-gateway-workbuddy/deepseek-v4.1-flash-high"),
    ).toHaveAttribute("aria-checked", "true");
    expect(
      screen.getByTestId("picker-thinking-local-gateway-workbuddy/deepseek-v4.1-flash-max"),
    ).toHaveTextContent("Max");
    expect(
      screen.queryByTestId("picker-thinking-local-gateway-workbuddy/deepseek-v4.1-flash-medium"),
    ).toBeNull();
  });

  it("支持在选择器渲染视觉徽标并通过 Shift+Tab 按模型真实支持档位循环切换思考强度", async () => {
    const user = userEvent.setup();
    const onSelectModelThinkingLevel = vi.fn();

    render(
      <ComposerSeat
        input=""
        composerRef={{ current: null }}
        onInputChange={vi.fn()}
        pending={false}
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
        onSend={vi.fn()}
        onSendPlain={vi.fn()}
        onInterject={vi.fn()}
        onStop={vi.fn()}
        promptDialog={null}
        onPromptDialogChange={vi.fn()}
        onSubmitPrompt={vi.fn()}
        usedPct={0}
        modelLabel="workbuddy/deepseek-v4.1-flash"
        activeProfileId="local-gateway"
        thinkingLevel="low"
        onSelectModelThinkingLevel={onSelectModelThinkingLevel}
        registryGroups={[
          {
            profile_id: "local-gateway",
            name: "本地网关 (3425)",
            provider: "custom",
            base_url: "http://127.0.0.1:3425/v1",
            protocol: "openai",
            auth_type: "api_key",
            source: "profile",
            configured: true,
            active: true,
            api_key_hint: "ma••ie",
            thinking_level: "low",
            models: [
              {
                profile_id: "local-gateway",
                profile_name: "本地网关 (3425)",
                provider: "custom",
                model_id: "workbuddy/deepseek-v4.1-flash",
                label: "DeepSeek-V4.1-Flash",
                base_url: "http://127.0.0.1:3425/v1",
                protocol: "openai",
                auth_type: "api_key",
                source: "profile",
                configured: true,
                active: true,
                api_key_hint: "ma••ie",
                thinking_level: "low",
                context_window: 1000000,
                max_output_tokens: 128000,
                is_reasoning: true,
                supports_prompt_cache: false,
                supports_vision: true,
                input_modalities: ["text", "image"],
                supported_thinking_levels: ["off", "low", "high", "max"],
                visible_in_picker: true,
              },
            ],
          },
        ]}
        onOpenContext={vi.fn()}
        onOpenModelSettings={vi.fn()}
      />,
    );

    const textarea = screen.getByRole("textbox");
    await user.click(textarea);
    await user.keyboard("{Shift>}{Tab}{/Shift}");
    expect(onSelectModelThinkingLevel).toHaveBeenCalledWith(
      "local-gateway",
      "custom",
      "workbuddy/deepseek-v4.1-flash",
      "high",
      true,
    );

    await user.click(screen.getByTestId("composer-model-picker-trigger"));
    expect(
      screen.getByTestId("picker-vision-local-gateway-workbuddy/deepseek-v4.1-flash"),
    ).toHaveTextContent("视觉");
    await user.keyboard("{Shift>}{Tab}{/Shift}");
    expect(onSelectModelThinkingLevel).toHaveBeenCalledTimes(2);
  });

  it("支持图片上传按钮、粘贴图片、预览删除及非视觉模型防护提示", async () => {
    const user = userEvent.setup();
    const onAddImages = vi.fn();
    const onRemoveAttachment = vi.fn();
    const onSendPlain = vi.fn();
    const onInsertCommand = vi.fn();
    const setMenu = vi.fn();

    const { rerender } = render(
      <ComposerSeat
        input=""
        composerRef={{ current: null }}
        onInputChange={vi.fn()}
        pending={false}
        hasIndex
        hasConversation
        sendBehavior="queue"
        queued={[]}
        removeQueued={vi.fn()}
        menu={null}
        setMenu={setMenu}
        menuIndex={0}
        setMenuIndex={vi.fn()}
        menuListRef={{ current: null }}
        menuOptions={[]}
        menuTotal={0}
        addMenuSkills={[]}
        onInsertCommand={onInsertCommand}
        onPickSkill={vi.fn()}
        onPickFile={vi.fn()}
        onOpenSkillDetail={vi.fn()}
        onSend={onSendPlain}
        onSendPlain={onSendPlain}
        onInterject={vi.fn()}
        onStop={vi.fn()}
        promptDialog={null}
        onPromptDialogChange={vi.fn()}
        onSubmitPrompt={vi.fn()}
        usedPct={0}
        modelLabel="workbuddy/deepseek-v4.1-flash"
        supportsVision={true}
        attachments={[]}
        onAddImages={onAddImages}
        onRemoveAttachment={onRemoveAttachment}
        onOpenContext={vi.fn()}
        onOpenModelSettings={vi.fn()}
      />,
    );

    expect(screen.queryByTestId("composer-upload-image-btn")).toBeNull();

    // 点击 + 号按钮应展开紧凑的「添加上下文」菜单
    const addBtn = screen.getByRole("button", { name: "添加上下文" });
    expect(addBtn).toBeInTheDocument();
    await user.click(addBtn);

    const addMenu = screen.getByTestId("composer-add-context-menu");
    expect(addMenu).toHaveTextContent("添加上下文");
    expect(addMenu).toHaveTextContent("文件");
    expect(addMenu).toHaveTextContent("提及");
    expect(addMenu).toHaveTextContent("操作");

    // 1) 点击「文件」触发资源管理器并关闭弹层
    const fileInput = screen.getByTestId("composer-image-input") as HTMLInputElement;
    const clickSpy = vi.spyOn(fileInput, "click").mockImplementation(() => {});
    await user.click(screen.getByRole("button", { name: "文件" }));
    expect(clickSpy).toHaveBeenCalledTimes(1);
    expect(setMenu).toHaveBeenCalledWith(null);
    expect(screen.queryByTestId("composer-add-context-menu")).toBeNull();
    clickSpy.mockRestore();

    // 2) 再次打开点击「提及」插入 @ 文件引用
    await user.click(addBtn);
    await user.click(screen.getByRole("button", { name: "提及" }));
    expect(onInsertCommand).toHaveBeenCalledWith("file");
    expect(screen.queryByTestId("composer-add-context-menu")).toBeNull();

    // 3) 再次打开点击「操作」切换到斜杠命令列表
    await user.click(addBtn);
    await user.click(screen.getByRole("button", { name: "操作" }));
    expect(setMenu).toHaveBeenCalledWith({ kind: "command", query: "", scope: "slash" });
    expect(screen.queryByTestId("composer-add-context-menu")).toBeNull();

    const pngFile = new File(["fake-png"], "demo.png", { type: "image/png" });
    await user.upload(fileInput, pngFile);
    expect(onAddImages).toHaveBeenCalledTimes(1);

    // 粘贴图片事件触发上传回调
    const textarea = screen.getByRole("textbox");
    fireEvent.paste(textarea, {
      clipboardData: {
        items: [
          {
            kind: "file",
            type: "image/png",
            getAsFile: () => pngFile,
          },
        ],
      },
    });
    expect(onAddImages).toHaveBeenCalledTimes(2);

    // 有待发附件、无文本时，视觉模型允许直接发送；缩略图位于输入框上方且支持点击预览
    const attachments = [
      {
        id: "att-1",
        name: "demo.png",
        mime_type: "image/png",
        size_bytes: 120,
        url: "/api/workspaces/w/chat/attachments/att-1",
        preview_url: "data:image/png;base64,AAA",
      },
    ];
    rerender(
      <ComposerSeat
        input=""
        composerRef={{ current: null }}
        onInputChange={vi.fn()}
        pending={false}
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
        onSend={onSendPlain}
        onSendPlain={onSendPlain}
        onInterject={vi.fn()}
        onStop={vi.fn()}
        promptDialog={null}
        onPromptDialogChange={vi.fn()}
        onSubmitPrompt={vi.fn()}
        usedPct={0}
        modelLabel="workbuddy/deepseek-v4.1-flash"
        supportsVision={true}
        attachments={attachments}
        onAddImages={onAddImages}
        onRemoveAttachment={onRemoveAttachment}
        onOpenContext={vi.fn()}
        onOpenModelSettings={vi.fn()}
      />,
    );
    const bar = screen.getByTestId("composer-attachments-bar");
    expect(bar).toBeInTheDocument();
    // 确认预览条位于聊天框容器外上方（与 textarea 所在容器为兄弟前后关系）
    const boxPos = bar.compareDocumentPosition(screen.getByRole("textbox"));
    expect(boxPos & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

    await user.click(screen.getByTestId("composer-attachment-preview-att-1"));
    expect(screen.getByTestId("composer-image-lightbox")).toBeInTheDocument();
    await user.click(screen.getByTestId("composer-image-lightbox-close"));
    expect(screen.queryByTestId("composer-image-lightbox")).toBeNull();

    const sendBtn = screen.getByRole("button", { name: "发送" });
    expect(sendBtn).toBeEnabled();
    await user.click(sendBtn);
    expect(onSendPlain).toHaveBeenCalledTimes(1);

    await user.click(screen.getByTestId("composer-attachment-remove-att-1"));
    expect(onRemoveAttachment).toHaveBeenCalledWith("att-1");

    // 切到非视觉模型后显示警示并禁用发送按钮
    rerender(
      <ComposerSeat
        input="看看图"
        composerRef={{ current: null }}
        onInputChange={vi.fn()}
        pending={false}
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
        onSend={onSendPlain}
        onSendPlain={onSendPlain}
        onInterject={vi.fn()}
        onStop={vi.fn()}
        promptDialog={null}
        onPromptDialogChange={vi.fn()}
        onSubmitPrompt={vi.fn()}
        usedPct={0}
        modelLabel="deepseek-reasoner"
        supportsVision={false}
        attachments={attachments}
        onAddImages={onAddImages}
        onRemoveAttachment={onRemoveAttachment}
        onOpenContext={vi.fn()}
        onOpenModelSettings={vi.fn()}
      />,
    );
    expect(screen.getByTestId("composer-vision-warning")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "发送" })).toBeDisabled();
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
