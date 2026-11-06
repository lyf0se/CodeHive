import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useLocaleStore } from "@/i18n";

import { ComposerSeat } from "./ComposerSeat";

beforeEach(() => {
  useLocaleStore.setState({ locale: "zh" });
});

function renderSeat(overrides: {
  onInputChange?: (value: string, caret: number) => void;
  removeQueued?: (id: string) => void;
  onSendPlain?: () => void;
  onSend?: () => void;
  onTogglePlanMode?: () => void;
  planMode?: boolean;
} = {}) {
  return render(
    <ComposerSeat
      input="写个测试"
      composerRef={{ current: null }}
      onInputChange={overrides.onInputChange ?? vi.fn()}
      pending={false}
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
      onStop={vi.fn()}
      onStartRun={vi.fn()}
      runPending={false}
      planMode={overrides.planMode ?? false}
      onTogglePlanMode={overrides.onTogglePlanMode ?? vi.fn()}
      promptDialog={null}
      onPromptDialogChange={vi.fn()}
      onSubmitPrompt={vi.fn()}
      usedPct={12.3}
      modelLabel={undefined}
      onOpenContext={vi.fn()}
      onOpenModelSettings={vi.fn()}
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

  it("计划模式按钮展示 aria-pressed 并回调 onTogglePlanMode", async () => {
    const user = userEvent.setup();
    const onTogglePlanMode = vi.fn();
    renderSeat({ planMode: true, onTogglePlanMode });

    const button = screen.getByRole("button", { pressed: true });
    expect(button).toHaveAttribute("title");
    await user.click(button);
    expect(onTogglePlanMode).toHaveBeenCalledTimes(1);
  });
});
