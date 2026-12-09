import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useLocaleStore } from "@/i18n";

import { StatusSeat } from "./StatusSeat";

beforeEach(() => {
  useLocaleStore.setState({ locale: "zh" });
});

describe("StatusSeat", () => {
  it("渲染运行轨迹浮层，点遮罩回调 onDismiss；不再渲染工作区改动区块", () => {
    const change = { status: "M", path: "src/app.ts" };
    const onOpenChange = vi.fn();
    const onDismiss = vi.fn();
    const { container } = render(
      <StatusSeat
        changes={[change]}
        branch="main"
        steps={[]}
        tests={[]}
        servers={[]}
        onOpenChange={onOpenChange}
        onOpenTests={vi.fn()}
        onDismiss={onDismiss}
      />,
    );

    // 工作区改动区块已从浮层移除（见 1a6d86f），seat 只透传运行轨迹。
    expect(screen.getByTestId("status-popover")).toBeInTheDocument();
    expect(screen.queryByText("main")).toBeNull();
    expect(screen.queryByTitle("M · src/app.ts")).toBeNull();

    // 遮罩是 seat 的第一个子元素（与迁移前 AiPanel 里的内联 div 一致）。
    fireEvent.click(container.firstElementChild!);
    expect(onDismiss).toHaveBeenCalledTimes(1);
  });
});
