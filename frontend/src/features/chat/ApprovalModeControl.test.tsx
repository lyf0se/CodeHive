import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";

import { useLocaleStore } from "@/i18n";
import { useApprovalMode } from "@/store/approvalMode";

import { ApprovalModeControl } from "./ApprovalModeControl";

beforeEach(() => {
  useLocaleStore.setState({ locale: "zh" });
  useApprovalMode.setState({ mode: "ask" });
  window.localStorage.clear();
});

describe("ApprovalModeControl", () => {
  it("switches to the other modes immediately", async () => {
    const user = userEvent.setup();
    render(<ApprovalModeControl />);

    await user.click(screen.getByRole("button", { name: "访问权限" }));
    await user.click(screen.getByRole("menuitemradio", { name: /帮我批准/ }));

    expect(useApprovalMode.getState().mode).toBe("auto");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("does not enable full access before confirmation", async () => {
    const user = userEvent.setup();
    render(<ApprovalModeControl />);

    await user.click(screen.getByRole("button", { name: "访问权限" }));
    await user.click(screen.getByRole("menuitemradio", { name: /完全访问/ }));

    expect(await screen.findByRole("dialog")).toBeInTheDocument();
    expect(useApprovalMode.getState().mode).toBe("ask");

    await user.click(screen.getByRole("button", { name: "取消" }));
    expect(useApprovalMode.getState().mode).toBe("ask");
  });

  it("enables full access after confirmation", async () => {
    const user = userEvent.setup();
    render(<ApprovalModeControl />);

    await user.click(screen.getByRole("button", { name: "访问权限" }));
    await user.click(screen.getByRole("menuitemradio", { name: /完全访问/ }));
    await user.click(await screen.findByRole("button", { name: "确认" }));

    expect(useApprovalMode.getState().mode).toBe("full");
    expect(screen.getByRole("button", { name: "访问权限" })).toHaveTextContent(
      "完全访问",
    );
  });
});
