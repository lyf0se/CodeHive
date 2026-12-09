import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useLocaleStore } from "@/i18n";
import { AddMenu, getVisibleMenuItems } from "./AddMenu";
import { stripLeadingSlash } from "./AiPanel";

beforeEach(() => {
  useLocaleStore.setState({ locale: "zh" });
  Element.prototype.scrollIntoView = vi.fn();
});

describe("AddMenu & 斜杠命令优化", () => {
  it("斜杠菜单仅含 goal/compact/plan/remember/memory/export 与技能，且不含其他冗余项", () => {
    const slashItems = getVisibleMenuItems(
      "slash",
      "",
      [{ name: "ui-ux-pro-max", description: "很长的技能描述" }],
      (key) => key,
    );
    expect(slashItems.map((item) => item.name)).toEqual([
      "goal",
      "compact",
      "plan",
      "remember",
      "memory",
      "export",
      "ui-ux-pro-max",
    ]);
  });

  it("指令与技能行不带前导斜杠、单行左对齐省略（truncate），并用 title 保留完整说明", async () => {
    const user = userEvent.setup();
    const longDesc =
      "UI/UX design intelligence for web and mobile. Searchable local database with 50+ styles, 161 color palettes.";
    const onSkill = vi.fn();
    const onClose = vi.fn();

    render(
      <AddMenu
        open
        scope="slash"
        skills={[{ name: "ui-ux-pro-max", description: longDesc }]}
        onClose={onClose}
        onSelect={vi.fn()}
        onSkill={onSkill}
      />,
    );

    expect(screen.queryByText("/file")).toBeNull();
    expect(screen.queryByText("/image")).toBeNull();
    expect(screen.queryByText("/feedback")).toBeNull();
    expect(screen.queryByText("/todos")).toBeNull();
    expect(screen.queryByText("/permission")).toBeNull();
    expect(screen.queryByText("/model")).toBeNull();
    expect(screen.queryByText("/context")).toBeNull();
    expect(screen.queryByText("/goal")).toBeNull();
    expect(screen.queryByText("/ui-ux-pro-max")).toBeNull();

    expect(screen.getByText("goal")).toBeInTheDocument();
    expect(screen.getByText("ui-ux-pro-max")).toBeInTheDocument();

    const descEl = screen.getByText(longDesc);
    expect(descEl).toHaveClass("truncate", "text-left");
    expect(descEl).toHaveAttribute("title", longDesc);

    await user.click(screen.getByRole("button", { name: /ui-ux-pro-max/ }));
    expect(onSkill).toHaveBeenCalledWith("ui-ux-pro-max");
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("stripLeadingSlash 清除选中技能/命令后残留的前导 / 与前缀词", () => {
    expect(stripLeadingSlash("/")).toBe("");
    expect(stripLeadingSlash("/orc")).toBe("");
    expect(stripLeadingSlash("/ui-ux 帮我优化按钮")).toBe("帮我优化按钮");
    expect(stripLeadingSlash("正常正文 /plan")).toBe("正常正文 /plan");
  });
});
