import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { Modal } from "./Modal";

describe("Modal", () => {
  it("renders the title, description and children when open", () => {
    render(
      <Modal open onOpenChange={() => {}} title="设置" description="调整外观">
        <p>弹窗内容</p>
      </Modal>,
    );

    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(screen.getByText("设置")).toBeInTheDocument();
    expect(screen.getByText("调整外观")).toBeInTheDocument();
    expect(screen.getByText("弹窗内容")).toBeInTheDocument();
  });

  it("asks the parent to close on Escape", async () => {
    const onOpenChange = vi.fn();
    render(
      <Modal open onOpenChange={onOpenChange} title="设置">
        <p>内容</p>
      </Modal>,
    );

    await userEvent.keyboard("{Escape}");

    expect(onOpenChange).toHaveBeenCalledWith(false);
  });

  it("does not render when closed", () => {
    render(
      <Modal open={false} onOpenChange={() => {}} title="设置">
        <p>内容</p>
      </Modal>,
    );

    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });
});
