import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useLocaleStore } from "@/i18n";
import { MessageRow } from "./MessageRow";

vi.mock("@/lib/auth", () => ({
  getApiToken: () => "",
  askApiToken: vi.fn(),
}));

describe("MessageRow 多模态图片展示", () => {
  beforeEach(() => {
    useLocaleStore.setState({ locale: "zh" });
  });

  it("在用户消息气泡中渲染上传的图片缩略图并支持点击全屏预览与关闭", async () => {
    const user = userEvent.setup();
    render(
      <MessageRow
        message={{
          id: "msg-img-1",
          role: "user",
          content: "帮我检查这张截图的报错",
          attachments: [
            {
              id: "att-1",
              name: "error-screenshot.png",
              mime_type: "image/png",
              size_bytes: 128,
              url: "/api/workspaces/ws-1/chat/attachments/att-1",
              preview_url: "data:image/png;base64,iVBORw0KGgo=",
            },
          ],
        }}
        onCitation={vi.fn()}
        onOpenFile={vi.fn()}
        onOpenRun={vi.fn()}
      />,
    );

    const userMsg = screen.getByTestId("user-message");
    expect(userMsg).toHaveClass("items-end");
    expect(screen.queryByText("你")).toBeNull();

    const bubble = screen.getByTestId("user-message-bubble");
    expect(bubble).toHaveTextContent("帮我检查这张截图的报错");
    expect(bubble.querySelector("[data-testid='message-attachment-img-btn']")).toBeNull();

    const imgBtn = screen.getByTestId("message-attachment-img-btn");
    // 附件位于文字气泡上方（DOM 顺序在气泡之前）
    expect(
      Boolean(
        imgBtn.compareDocumentPosition(bubble) & Node.DOCUMENT_POSITION_FOLLOWING,
      ),
    ).toBe(true);

    const img = screen.getByTestId("message-attachment-img");
    expect(img).toHaveAttribute("alt", "error-screenshot.png");
    expect(screen.queryByTestId("image-lightbox-overlay")).toBeNull();

    await user.click(imgBtn);
    expect(screen.getByTestId("image-lightbox-overlay")).toBeInTheDocument();

    await user.click(screen.getByTestId("image-lightbox-close"));
    expect(screen.queryByTestId("image-lightbox-overlay")).toBeNull();
  });

  it("用户消息不渲染头像和「你」标签，且编辑按钮可触发回调", async () => {
    const user = userEvent.setup();
    const onEdit = vi.fn();
    render(
      <MessageRow
        message={{
          id: "msg-user-edit-1",
          role: "user",
          content: "帮我优化这段代码",
        }}
        onEdit={onEdit}
        onCitation={vi.fn()}
        onOpenFile={vi.fn()}
        onOpenRun={vi.fn()}
      />,
    );

    expect(screen.queryByText("你")).toBeNull();
    expect(screen.getByTestId("user-message-bubble")).toHaveTextContent("帮我优化这段代码");

    const editBtn = screen.getByRole("button", { name: "编辑消息" });
    await user.click(editBtn);
    expect(onEdit).toHaveBeenCalledTimes(1);
  });

  it("run_tests 步骤根据 enforcement 分别显示「本地测试 + Host」与「沙箱测试 + Docker」", async () => {
    const user = userEvent.setup();
    render(
      <MessageRow
        message={{
          id: "msg-tests-1",
          role: "assistant",
          content: "测试已完成。",
          steps: [
            {
              id: "step-local",
              tool: "run_tests",
              status: "error",
              enforcement: "partial",
              args: 'command=["python", "-m", "pytest"]',
              output: "failed",
            },
            {
              id: "step-docker",
              tool: "run_tests",
              status: "error",
              enforcement: "full",
              args: 'command=["python", "-m", "pytest"]',
              output: "failed in docker",
            },
          ],
        }}
        onCitation={vi.fn()}
        onOpenFile={vi.fn()}
        onOpenRun={vi.fn()}
      />,
    );

    await user.click(screen.getByRole("button", { name: "展开 / 收起步骤" }));

    expect(screen.getByText("本地测试")).toBeInTheDocument();
    expect(screen.getByText("Host")).toBeInTheDocument();
    expect(screen.getByText("沙箱测试")).toBeInTheDocument();
    expect(screen.getByText("Docker")).toBeInTheDocument();
  });
});
