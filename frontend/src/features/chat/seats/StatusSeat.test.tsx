import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useLocaleStore } from "@/i18n";

import { StatusSeat } from "./StatusSeat";

beforeEach(() => {
  useLocaleStore.setState({ locale: "zh" });
});

describe("StatusSeat", () => {
  it("渲染工作区改动 chip，点击回调 onOpenChange；点遮罩回调 onDismiss", async () => {
    const user = userEvent.setup();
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

    expect(screen.getByText("main")).toBeInTheDocument();
    await user.click(screen.getByTitle("M · src/app.ts"));
    expect(onOpenChange).toHaveBeenCalledWith(change);

    // 遮罩是 seat 的第一个子元素（与迁移前 AiPanel 里的内联 div 一致）。
    fireEvent.click(container.firstElementChild!);
    expect(onDismiss).toHaveBeenCalledTimes(1);
  });
});
