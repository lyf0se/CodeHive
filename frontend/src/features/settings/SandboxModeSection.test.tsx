import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { Topbar } from "@/components/layout/Topbar";
import { useLocaleStore } from "@/i18n";
import { api } from "@/lib/api";
import type { SandboxStatus, Workspace } from "@/lib/types";
import { useSettingsStore } from "@/store/settings";
import { SandboxModeSection } from "./SandboxModeSection";

function createWrapper() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return function Wrapper({ children }: { children: ReactNode }) {
    return (
      <MemoryRouter>
        <QueryClientProvider client={client}>{children}</QueryClientProvider>
      </MemoryRouter>
    );
  };
}

function makeStatus(overrides: Partial<SandboxStatus> = {}): SandboxStatus {
  return {
    mode: "subprocess",
    full: false,
    enforcement: "partial",
    reason: "subprocess mode",
    warning: "执行运行在宿主机进程中（未隔离），仅供本地开发调试使用",
    can_switch: true,
    docker_available: true,
    docker_reason: "docker ok",
    ...overrides,
  };
}

const SAMPLE_WORKSPACE: Workspace = {
  id: "ws-1",
  name: "CodeHive",
  root_path: "D:\\Develop\\CodeHive",
  source_type: "local",
  git_url: null,
  git_branch: null,
  status: "ready",
  primary_language: "python",
  languages: ["python"],
  active_index_job_id: null,
  error_message: null,
  last_opened_at: null,
  created_at: "2026-12-08T10:00:00Z",
  updated_at: "2026-12-08T10:00:00Z",
};

beforeEach(() => {
  useLocaleStore.setState({ locale: "zh" });
  useSettingsStore.setState({ open: false, section: "general" });
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("SandboxModeSection", () => {
  it("展示当前沙箱状态并支持切换为 Docker 隔离模式", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "sandboxStatus").mockResolvedValue(makeStatus());
    const setSpy = vi
      .spyOn(api, "setSandboxMode")
      .mockResolvedValue(
        makeStatus({ mode: "docker", full: true, enforcement: "full", warning: null }),
      );

    render(<SandboxModeSection />, { wrapper: createWrapper() });

    expect(await screen.findByText("Docker 沙箱已就绪")).toBeInTheDocument();
    const dockerBtn = screen.getByRole("button", { name: /Docker 容器隔离/ });
    await user.click(dockerBtn);

    await waitFor(() => {
      expect(setSpy).toHaveBeenCalledWith("docker");
    });
    expect(await screen.findByText("Docker 隔离")).toBeInTheDocument();
  });

  it("服务端只读模式禁用沙箱切换并显示锁定提示", async () => {
    vi.spyOn(api, "sandboxStatus").mockResolvedValue(
      makeStatus({ can_switch: false, docker_available: false, docker_reason: "daemon stopped" }),
    );

    render(<SandboxModeSection />, { wrapper: createWrapper() });

    expect(await screen.findByText(/服务端模式由环境变量锁定/)).toBeInTheDocument();
    expect(screen.getByText(/Docker 暂不可用：daemon stopped/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Docker 容器隔离/ })).toBeDisabled();
  });
});

describe("Topbar sandbox switcher", () => {
  it("点击顶部栏宿主机徽章弹出切换浮层，可直接切换模式或跳转安全设置", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "gitStatus").mockResolvedValue({
      available: false,
      branch: "",
      changes: [],
      commits: [],
      error: "",
    });
    vi.spyOn(api, "sandboxStatus").mockResolvedValue(makeStatus());
    vi.spyOn(api, "execTrust").mockResolvedValue({ trusted: true, global_allow: false });
    const setSpy = vi
      .spyOn(api, "setSandboxMode")
      .mockResolvedValue(
        makeStatus({ mode: "docker", full: true, enforcement: "full", warning: null }),
      );

    render(
      <Topbar
        current={SAMPLE_WORKSPACE}
        workspaces={[SAMPLE_WORKSPACE]}
        sideOpen
        aiOpen
        panelOpen={false}
        onMenu={vi.fn()}
        onCommand={vi.fn()}
        onToggleSide={vi.fn()}
        onToggleAi={vi.fn()}
        onTogglePanel={vi.fn()}
      />,
      { wrapper: createWrapper() },
    );

    const badge = await screen.findByTestId("sandbox-badge");
    expect(badge).toHaveTextContent("宿主机 (非隔离)");
    await user.click(badge);

    const dockerOption = await screen.findByRole("button", { name: /Docker 隔离/ });
    await user.click(dockerOption);

    await waitFor(() => {
      expect(setSpy).toHaveBeenCalledWith("docker");
    });
    expect(badge).toHaveTextContent("Docker 隔离");

    await user.click(screen.getByRole("button", { name: /前往安全设置/ }));
    expect(useSettingsStore.getState().open).toBe(true);
    expect(useSettingsStore.getState().section).toBe("security");
  });

  it("工作区未授予执行信任时在顶栏沙箱菜单提示锁定 Docker，并支持一键信任", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "gitStatus").mockResolvedValue({
      available: false,
      branch: "",
      changes: [],
      commits: [],
      error: "",
    });
    vi.spyOn(api, "sandboxStatus").mockResolvedValue(makeStatus());
    const execTrustSpy = vi
      .spyOn(api, "execTrust")
      .mockResolvedValueOnce({ trusted: false, global_allow: false })
      .mockResolvedValue({ trusted: true, global_allow: false });
    const setTrustSpy = vi
      .spyOn(api, "setExecTrust")
      .mockResolvedValue({ trusted: true, global_allow: false });

    render(
      <Topbar
        current={SAMPLE_WORKSPACE}
        workspaces={[SAMPLE_WORKSPACE]}
        sideOpen
        aiOpen
        panelOpen={false}
        onMenu={vi.fn()}
        onCommand={vi.fn()}
        onToggleSide={vi.fn()}
        onToggleAi={vi.fn()}
        onTogglePanel={vi.fn()}
      />,
      { wrapper: createWrapper() },
    );

    const badge = await screen.findByTestId("sandbox-badge");
    await waitFor(() => {
      expect(badge).toHaveTextContent("未信任 · Docker 隔离");
    });

    await user.click(badge);
    const warning = await screen.findByTestId("sandbox-untrusted-warning");
    expect(warning).toHaveTextContent("当前工作区未授予执行信任");
    expect(execTrustSpy).toHaveBeenCalledWith(SAMPLE_WORKSPACE.id);

    await user.click(screen.getByRole("button", { name: "一键信任此工作区" }));
    await waitFor(() => {
      expect(setTrustSpy).toHaveBeenCalledWith(SAMPLE_WORKSPACE.id, true);
    });
    await waitFor(() => {
      expect(screen.queryByTestId("sandbox-untrusted-warning")).toBeNull();
    });
    await waitFor(() => {
      expect(badge).toHaveTextContent("宿主机 (非隔离)");
    });
  });
});
