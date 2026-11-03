import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { PaneHeader, PaneHeaderButton } from "./PaneHeader";

describe("PaneHeader", () => {
  it("renders title, count, meta and actions", () => {
    render(
      <PaneHeader
        title="文件"
        count={12}
        meta={<span>main</span>}
        actions={<PaneHeaderButton label="关闭">×</PaneHeaderButton>}
      />,
    );

    expect(screen.getByText("文件")).toBeInTheDocument();
    expect(screen.getByText("12")).toBeInTheDocument();
    expect(screen.getByText("main")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "关闭" })).toBeInTheDocument();
  });

  it("switches segmented tabs", async () => {
    const onChange = vi.fn();
    render(
      <PaneHeader
        tabs={{
          value: "files",
          ariaLabel: "资源管理器",
          options: [
            { value: "files", label: "文件" },
            { value: "outline", label: "大纲" },
          ],
          onChange,
        }}
      />,
    );

    expect(screen.getByRole("group", { name: "资源管理器" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "文件" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(screen.getByRole("button", { name: "大纲" })).toHaveAttribute(
      "aria-pressed",
      "false",
    );

    await userEvent.click(screen.getByRole("button", { name: "大纲" }));

    expect(onChange).toHaveBeenCalledWith("outline");
  });

  it("uses a separate aria label for toggle buttons", () => {
    render(
      <PaneHeaderButton label="进入评审布局" ariaLabel="评审布局" pressed>
        评审
      </PaneHeaderButton>,
    );

    const button = screen.getByRole("button", { name: "评审布局" });

    expect(button).toHaveAttribute("title", "进入评审布局");
    expect(button).toHaveAttribute("aria-pressed", "true");
  });
});
