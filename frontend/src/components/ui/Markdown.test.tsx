import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";

import { useLocaleStore } from "@/i18n";
import { Markdown } from "./Markdown";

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
});
