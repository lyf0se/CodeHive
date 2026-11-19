import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useLocaleStore } from "@/i18n";

import { ComposerSeat } from "./ComposerSeat";

beforeEach(() => {
  useLocaleStore.setState({ locale: "zh" });
});

function renderSeat(overrides: {
  input?: string;
  onInputChange?: (value: string, caret: number) => void;
  removeQueued?: (id: string) => void;
  onSendPlain?: () => void;
  onSend?: () => void;
  onStop?: () => void;
  pending?: boolean;
  activeMode?: { type: "plan" | "goal" | "skill"; name?: string } | null;
  onClearMode?: () => void;
} = {}) {
  return render(
    <ComposerSeat
      input={overrides.input ?? "写个测试"}
      composerRef={{ current: null }}
      onInputChange={overrides.onInputChange ?? vi.fn()}
      pending={overrides.pending ?? false}
      hasIndex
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
      onInterject={vi.fn()}
      onStop={overrides.onStop ?? vi.fn()}
      onStartRun={vi.fn()}
      runPending={false}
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

  it("运行中无字显示暂停按钮，点击走 onStop；有字显示发送箭头，点击走 onSend 排队", async () => {
    const user = userEvent.setup();
    const onStop = vi.fn();
    const onSend = vi.fn();

    // 1. pending 且无字 -> 仅显示暂停/停止按钮
    const { rerender } = renderSeat({
      pending: true,
      input: "",
      onStop,
      onSend,
    });
    const stopBtn = screen.getByRole("button", { name: "停止生成" });
    expect(stopBtn).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "发送" })).toBeNull();
    await user.click(stopBtn);
    expect(onStop).toHaveBeenCalledTimes(1);

    // 2. pending 且有字 -> 仅显示排队发送箭头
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
        onInterject={vi.fn()}
        onStop={onStop}
        onStartRun={vi.fn()}
        runPending={false}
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
  });
});
