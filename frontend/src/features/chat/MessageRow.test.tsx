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

    const img = screen.getByTestId("message-attachment-img");
    expect(img).toHaveAttribute("alt", "error-screenshot.png");
    expect(screen.queryByTestId("image-lightbox-overlay")).toBeNull();

    await user.click(screen.getByTestId("message-attachment-img-btn"));
    expect(screen.getByTestId("image-lightbox-overlay")).toBeInTheDocument();

    await user.click(screen.getByTestId("image-lightbox-close"));
    expect(screen.queryByTestId("image-lightbox-overlay")).toBeNull();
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

  it("中断的助手消息完整保留已思考步骤且不渲染「继续生成」按钮", async () => {
    const user = userEvent.setup();
    render(
      <MessageRow
        message={{
          id: "msg-interrupted-1",
          role: "assistant",
          content: "",
          steps: [
            {
              id: "think-0",
              tool: "thinking",
              kind: "reasoning",
              status: "error",
              text: "已经思考了一半的内容",
            },
          ],
        }}
        onCitation={vi.fn()}
        onOpenFile={vi.fn()}
        onOpenRun={vi.fn()}
      />,
    );

    expect(screen.getByText(/已中断/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "继续生成" })).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "展开 / 收起步骤" }));
    await user.click(screen.getByRole("button", { name: /思考/ }));
    expect(screen.getByText(/已经思考了一半的内容/)).toBeInTheDocument();
  });
});
