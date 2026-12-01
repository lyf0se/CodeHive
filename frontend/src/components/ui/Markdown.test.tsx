import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useLocaleStore } from "@/i18n";
import { Markdown, splitMarkdownBlocks, stabilizeStreamingMarkdown } from "./Markdown";

beforeEach(() => {
  useLocaleStore.setState({ locale: "zh" });
});

describe("Markdown", () => {
  it("renders headings, tables and code fences", () => {
    render(
      <Markdown
        content={"# 标题\n\n| 列 | 值 |\n|---|---|\n| a | 1 |\n\n```python\nprint(1)\n```"}
      />,
    );

    expect(screen.getByRole("heading", { name: "标题" })).toBeInTheDocument();
    expect(screen.getByRole("table")).toBeInTheDocument();
    expect(screen.getByText("print(1)")).toBeInTheDocument();
  });

  it("escapes raw HTML instead of executing it", () => {
    render(<Markdown content={'<script>alert("x")</script><b>加粗</b>'} />);

    expect(document.querySelector("script")).toBeNull();
    expect(document.querySelector("b")).toBeNull();
    expect(document.body.textContent).toContain("<script>");
    expect(document.body.textContent).toContain("<b>加粗</b>");
  });

  it("drops images but keeps their alt text", () => {
    render(<Markdown content={"![示意图](https://example.com/a.png)"} />);

    expect(screen.queryByRole("img")).not.toBeInTheDocument();
    expect(screen.getByText("示意图")).toBeInTheDocument();
  });

  it("closes unclosed fences and inline code ticks during streaming", () => {
    expect(stabilizeStreamingMarkdown("正在查看 `test_app.py")).toBe("正在查看 `test_app.py`");
    expect(stabilizeStreamingMarkdown("示例：\n```python\nprint(1)")).toBe(
      "示例：\n```python\nprint(1)\n```",
    );

    const { container } = render(
      <Markdown streaming content={"示例：\n```python\nprint(1)"} />,
    );
    expect(container.querySelector(".md-code-block")).not.toBeNull();
    expect(container.querySelector(".md-code-lang")?.textContent).toBe("python");
  });

  it("renders a copyable header for code blocks", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText },
      configurable: true,
    });

    render(<Markdown content={"```ts\nconst x = 1;\n```"} />);

    const copyBtn = screen.getByRole("button", { name: "复制" });
    fireEvent.click(copyBtn);

    expect(writeText).toHaveBeenCalledWith("const x = 1;\n");
    await waitFor(() => {
      expect(copyBtn.textContent).toBe("已复制");
    });
  });

  it("splits top-level blocks and preserves prior block DOM nodes while streaming", async () => {
    const blocks = splitMarkdownBlocks("## 标题\n\n第一段\n\n```py\nx = 1\n```\n\n第二段");
    expect(blocks.length).toBe(4);

    const { container, rerender } = render(
      <Markdown streaming content={"## 标题\n\n第一段"} />,
    );
    const firstChunkBefore = container.querySelector(".md-chunk");
    expect(firstChunkBefore).not.toBeNull();

    rerender(<Markdown streaming content={"## 标题\n\n第一段\n\n追加段落"} />);
    await waitFor(() => {
      expect(container.textContent).toContain("追加段落");
    });

    const firstChunkAfter = container.querySelector(".md-chunk");
    expect(firstChunkAfter).toBe(firstChunkBefore);
  });
});
