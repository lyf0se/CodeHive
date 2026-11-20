import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";

import { useLocaleStore } from "@/i18n";
import { useTypeScaleStore } from "@/store/typeScale";
import { UI_PREFS_DEFAULTS, useUiPrefs } from "@/store/uiPrefs";
import { AppSettingsRows } from "./AppSettingsRows";

beforeEach(() => {
  useLocaleStore.setState({ locale: "zh" });
  window.localStorage.clear();
  useTypeScaleStore.setState({ scale: "compact", codeFontSize: null });
  useUiPrefs.setState(UI_PREFS_DEFAULTS);
});

describe("AppSettingsRows", () => {
  it("在通用页切换字号档位并持久化", async () => {
    const user = userEvent.setup();
    render(<AppSettingsRows />);

    const standard = screen.getByTestId("type-scale-option-standard");
    expect(standard).toHaveAttribute("aria-pressed", "false");
    expect(screen.getByTestId("type-scale-option-compact")).toHaveAttribute(
      "aria-pressed",
      "true",
    );

    await user.click(standard);

    expect(standard).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByTestId("type-scale-option-compact")).toHaveAttribute(
      "aria-pressed",
      "false",
    );
    expect(useTypeScaleStore.getState().scale).toBe("standard");
    expect(window.localStorage.getItem("codehive-type-scale")).toBe("standard");
    // 跟随档位时，代码字号预览取新档位的预设值（standard → 12.5px）。
    expect(screen.getByTestId("code-font-preview")).toHaveStyle({ fontSize: "12.5px" });
  });

  it("调整代码字号并支持跟随界面字号", async () => {
    const user = userEvent.setup();
    render(<AppSettingsRows />);

    const follow = screen.getByTestId("code-font-follow");
    const slider = screen.getByTestId("code-font-slider");
    const preview = screen.getByTestId("code-font-preview");

    expect(follow).toBeChecked();
    expect(slider).toBeDisabled();
    expect(preview).toHaveStyle({ fontSize: "12px" });

    // 取消跟随：滑杆可用，并把当前预设值固化为覆盖值。
    await user.click(follow);
    expect(follow).not.toBeChecked();
    expect(slider).toBeEnabled();
    expect(useTypeScaleStore.getState().codeFontSize).toBe(12);

    fireEvent.change(slider, { target: { value: "14" } });
    expect(useTypeScaleStore.getState().codeFontSize).toBe(14);
    expect(window.localStorage.getItem("codehive-code-font-size")).toBe("14");
    expect(preview).toHaveStyle({ fontSize: "14px" });

    // 重新跟随：清除覆盖值，回到档位预设值。
    await user.click(follow);
    expect(follow).toBeChecked();
    expect(useTypeScaleStore.getState().codeFontSize).toBeNull();
    expect(window.localStorage.getItem("codehive-code-font-size")).toBeNull();
    expect(preview).toHaveStyle({ fontSize: "12px" });
  });

  it("默认终端 Shell 为 powershell，支持切换为 git_bash / pwsh / bash 等并持久化", async () => {
    const user = userEvent.setup();
    render(<AppSettingsRows />);

    expect(useUiPrefs.getState().terminalShell).toBe("powershell");
    const select = screen.getByTestId("terminal-shell-select");
    expect(select).toHaveValue("powershell");

    await user.selectOptions(select, "git_bash");

    expect(select).toHaveValue("git_bash");
    expect(useUiPrefs.getState().terminalShell).toBe("git_bash");
    const stored = JSON.parse(window.localStorage.getItem("codehive-ui-prefs") ?? "{}");
    expect(stored.terminalShell).toBe("git_bash");
  });
});
