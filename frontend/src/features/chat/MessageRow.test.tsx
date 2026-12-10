import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useLocaleStore } from "@/i18n";
import { api } from "@/lib/api";
import { UI_PREFS_DEFAULTS, useUiPrefs } from "@/store/uiPrefs";
import { MessageRow } from "./MessageRow";

vi.mock("@/lib/auth", () => ({
  getApiToken: () => "",
  askApiToken: vi.fn(),
}));

vi.mock("@/components/code/DiffViewer", () => ({
  DiffViewer: ({
    path,
    original,
    modified,
  }: {
    path: string;
    original: string;
    modified: string;
  }) => (
    <div data-testid="mock-diff-viewer">
      <span data-testid="mock-diff-path">{path}</span>
      <pre data-testid="mock-diff-original">{original}</pre>
      <pre data-testid="mock-diff-modified">{modified}</pre>
    </div>
  ),
}));

describe("MessageRow 多模态图片展示", () => {
  beforeEach(() => {
    useLocaleStore.setState({ locale: "zh" });
    useUiPrefs.setState(UI_PREFS_DEFAULTS);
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

  it("用户消息不渲染头像和「你」标签，气泡下方展示复制、无损回溯与编辑操作栏", async () => {
    const user = userEvent.setup();
    const onEdit = vi.fn();
    const onRewind = vi.fn();
    const writeText = vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue(undefined);
    render(
      <MessageRow
        message={{
          id: "msg-user-edit-1",
          role: "user",
          content: "帮我优化这段代码",
          createdAt: new Date(Date.now() - 3 * 60_000).toISOString(),
        }}
        onEdit={onEdit}
        onRewind={onRewind}
        onCitation={vi.fn()}
        onOpenFile={vi.fn()}
        onOpenRun={vi.fn()}
      />,
    );

    expect(screen.queryByText("你")).toBeNull();
    expect(screen.getByTestId("user-message-bubble")).toHaveTextContent("帮我优化这段代码");

    const actionsBar = screen.getByTestId("user-message-actions");
    expect(actionsBar).toHaveTextContent("3 分钟前");

    await user.click(screen.getByRole("button", { name: "复制消息" }));
    expect(writeText).toHaveBeenCalledWith("帮我优化这段代码");

    await user.click(screen.getByRole("button", { name: "无损回溯到此轮（保留原分支）" }));
    expect(onRewind).toHaveBeenCalledTimes(1);

    await user.click(screen.getByRole("button", { name: "编辑消息" }));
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

  it("渲染图2风格可折叠「N 个文件已更改」卡片，展示目录与增删行数并响应审查与折叠", async () => {
    const user = userEvent.setup();
    const onOpenFile = vi.fn();

    const message = {
      id: "msg-changes-card-1",
      role: "assistant" as const,
      content: "已完成文件预览修复与测试。",
      changedFiles: [
        {
          path: "backend/tests/test_workspace_image_preview.py",
          status: "A",
          additions: 134,
          deletions: 0,
        },
        {
          path: "frontend/src/features/explorer/CodeExplorerPage.imagePreview.test.tsx",
          status: "A",
          additions: 145,
          deletions: 0,
        },
      ],
    };

    const { rerender } = render(
      <MessageRow
        message={message}
        onCitation={vi.fn()}
        onOpenFile={onOpenFile}
        onOpenRun={vi.fn()}
      />,
    );

    const card = screen.getByTestId("turn-changes");
    expect(card).toHaveTextContent("2 个文件已更改");
    expect(screen.getByTestId("turn-changes-totals")).toHaveTextContent("+279");
    expect(screen.getByTestId("turn-changes-totals")).toHaveTextContent("-0");

    const list = screen.getByTestId("turn-changes-list");
    expect(list).toHaveTextContent("test_workspace_image_preview.py");
    expect(list).toHaveTextContent("backend/tests");
    expect(list).toHaveTextContent("+134");
    expect(list).toHaveTextContent("CodeExplorerPage.imagePreview.test.tsx");
    expect(list).toHaveTextContent("frontend/src/features/explorer");
    expect(list).toHaveTextContent("+145");

    await user.click(screen.getByTestId("turn-changes-review-btn"));
    expect(onOpenFile).toHaveBeenCalledWith("backend/tests/test_workspace_image_preview.py");

    await user.click(
      screen.getByRole("button", { name: /CodeExplorerPage\.imagePreview\.test\.tsx/ }),
    );
    expect(onOpenFile).toHaveBeenLastCalledWith(
      "frontend/src/features/explorer/CodeExplorerPage.imagePreview.test.tsx",
    );

    // 折叠后列表隐藏，再次点击恢复展开
    await user.click(screen.getByTestId("turn-changes-toggle"));
    expect(screen.queryByTestId("turn-changes-list")).toBeNull();
    await user.click(screen.getByTestId("turn-changes-toggle"));
    expect(screen.getByTestId("turn-changes-list")).toBeInTheDocument();

    // 关闭「显示代码工作视图」开关后整张卡片隐藏
    useUiPrefs.setState({ showCodeWork: false });
    rerender(
      <MessageRow
        message={message}
        onCitation={vi.fn()}
        onOpenFile={onOpenFile}
        onOpenRun={vi.fn()}
      />,
    );
    expect(screen.queryByTestId("turn-changes")).toBeNull();
  });

  it("存在 turnCheckpointId 时点击「审查」打开本轮多文件 Diff 弹窗并支持单文件撤回与非快照分组", async () => {
    const user = userEvent.setup();
    const onOpenFile = vi.fn();
    const onRestoreCheckpoint = vi.fn();

    const getDiffSpy = vi
      .spyOn(api, "getCheckpointDiff")
      .mockResolvedValueOnce({
        checkpoint_id: "cp-turn-review-1",
        kind: "turn",
        label: "edit index.html",
        total_additions: 3,
        total_deletions: 1,
        changed_count: 2,
        files: [
          {
            path: "index.html",
            status: "modified",
            original: "<h1>Old</h1>",
            modified: "<h1>New</h1>\n<p>Hi</p>",
            binary: false,
            existed_before: true,
            exists_now: true,
            additions: 2,
            deletions: 1,
          },
          {
            path: "styles.css",
            status: "added",
            original: "",
            modified: "body { color: #111; }",
            binary: false,
            existed_before: false,
            exists_now: true,
            additions: 1,
            deletions: 0,
          },
        ],
      })
      .mockResolvedValueOnce({
        checkpoint_id: "cp-turn-review-1",
        kind: "turn",
        label: "edit index.html",
        total_additions: 1,
        total_deletions: 0,
        changed_count: 1,
        files: [
          {
            path: "index.html",
            status: "unchanged",
            original: "<h1>Old</h1>",
            modified: "<h1>Old</h1>",
            binary: false,
            existed_before: true,
            exists_now: true,
            additions: 0,
            deletions: 0,
          },
          {
            path: "styles.css",
            status: "added",
            original: "",
            modified: "body { color: #111; }",
            binary: false,
            existed_before: false,
            exists_now: true,
            additions: 1,
            deletions: 0,
          },
        ],
      });

    const restoreSpy = vi.spyOn(api, "restoreCheckpoint").mockResolvedValue({
      ok: true,
      restored: ["index.html"],
      restored_files: ["index.html"],
      checkpoint_id: "cp-turn-review-1",
      redo_checkpoint_id: "cp-redo-file-1",
    });

    render(
      <MessageRow
        workspaceId="ws-rev"
        conversationId="conv-rev"
        onCitation={vi.fn()}
        onOpenFile={onOpenFile}
        onOpenRun={vi.fn()}
        onRestoreCheckpoint={onRestoreCheckpoint}
        message={{
          id: "msg-review-1",
          role: "assistant",
          content: "已修改页面并生成脚本产物。",
          turnCheckpointId: "cp-turn-review-1",
          changedFiles: [
            { path: "index.html", status: "M", additions: 2, deletions: 1 },
            { path: "styles.css", status: "A", additions: 1, deletions: 0 },
            { path: "dist/bundle.js", status: "A", additions: 10, deletions: 0 },
          ],
        }}
      />,
    );

    await user.click(screen.getByTestId("turn-changes-review-btn"));
    expect(onOpenFile).not.toHaveBeenCalled();

    const modal = await screen.findByTestId("turn-review-modal");
    expect(modal).toHaveTextContent("2 个文件有差异");
    expect(await within(modal).findByTestId("mock-diff-path")).toHaveTextContent("index.html");
    expect(within(modal).getByTestId("mock-diff-original")).toHaveTextContent("<h1>Old</h1>");
    expect(within(modal).getByTestId("mock-diff-modified")).toHaveTextContent("<h1>New</h1>");
    expect(within(modal).getByText("非文件工具改动（无快照）")).toBeInTheDocument();
    expect(within(modal).getByText("dist/bundle.js")).toBeInTheDocument();

    // 切换到第二个文件查看 Diff，再切回 index.html 执行单文件撤回
    await user.click(within(modal).getByRole("button", { name: /styles\.css/ }));
    expect(await within(modal).findByTestId("mock-diff-path")).toHaveTextContent("styles.css");

    await user.click(within(modal).getByRole("button", { name: /index\.html/ }));
    await user.click(within(modal).getByRole("button", { name: "撤回此文件" }));

    await waitFor(() => {
      expect(restoreSpy).toHaveBeenCalledWith("ws-rev", "conv-rev", "cp-turn-review-1", {
        paths: ["index.html"],
      });
    });
    expect(getDiffSpy).toHaveBeenCalledTimes(2);
    expect(onRestoreCheckpoint).toHaveBeenCalledWith("cp-turn-review-1");
  });

  it("改动文件包含 HTML 页面时展示一键「预览」按钮并回调 onPreviewFile", async () => {
    const user = userEvent.setup();
    const onOpenFile = vi.fn();
    const onPreviewFile = vi.fn();

    render(
      <MessageRow
        onCitation={vi.fn()}
        onOpenFile={onOpenFile}
        onPreviewFile={onPreviewFile}
        onOpenRun={vi.fn()}
        message={{
          id: "msg-html-preview-1",
          role: "assistant",
          content: "已生成 hello.html。",
          changedFiles: [
            { path: "hello.html", status: "A", additions: 86, deletions: 0 },
            { path: "app.py", status: "M", additions: 3, deletions: 1 },
          ],
        }}
      />,
    );

    const previewBtns = screen.getAllByTestId("turn-change-preview-btn");
    expect(previewBtns).toHaveLength(1);

    await user.click(previewBtns[0]);
    expect(onPreviewFile).toHaveBeenCalledWith("hello.html");
    expect(onOpenFile).not.toHaveBeenCalled();
  });
});
