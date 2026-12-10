import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useLocaleStore } from "@/i18n";
import { api } from "@/lib/api";
import type { Workspace } from "@/lib/types";
import { TrustedRootsSection } from "@/features/settings/TrustedRootsSection";
import { AddWorkspaceDialog } from "./AddWorkspaceDialog";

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

function makeWorkspace(overrides: Partial<Workspace> = {}): Workspace {
  return {
    id: "ws-new",
    name: "empty_proj",
    root_path: "D:\\Projects\\empty_proj",
    source_type: "local",
    git_url: null,
    git_branch: null,
    status: "ready",
    primary_language: null,
    languages: [],
    active_index_job_id: null,
    error_message: null,
    last_opened_at: null,
    created_at: "2026-12-08T10:00:00Z",
    updated_at: "2026-12-08T10:00:00Z",
    ...overrides,
  };
}

beforeEach(() => {
  useLocaleStore.setState({ locale: "zh" });
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("AddWorkspaceDialog", () => {
  it("默认直接打开本机磁盘，支持路径跳转，并在接入未信任空目录时弹出信任确认并提交", async () => {
    const user = userEvent.setup();
    const fsListSpy = vi.spyOn(api, "fsList").mockImplementation(async (path) => {
      if (path === "E:\\Projects\\empty_proj") {
        return {
          path: "E:\\Projects\\empty_proj",
          parent: "E:\\Projects",
          entries: [],
          truncated: false,
          trusted: false,
          can_browse_all: true,
          is_fs_root: false,
        };
      }
      return {
        path: "",
        parent: null,
        entries: [{ name: "E:\\", path: "E:\\", is_dir: true, size_bytes: 0, language: null, has_children: true }],
        truncated: false,
        trusted: false,
        can_browse_all: true,
        is_fs_root: false,
      };
    });
    const createSpy = vi
      .spyOn(api, "createLocalWorkspace")
      .mockResolvedValue(makeWorkspace({ root_path: "E:\\Projects\\empty_proj" }));
    const execTrustSpy = vi
      .spyOn(api, "setExecTrust")
      .mockResolvedValue({ trusted: true, global_allow: false });
    vi.spyOn(api, "startIndex").mockResolvedValue({
      id: "job-1",
      workspace_id: "ws-new",
      status: "queued",
      file_count: 0,
      indexed_file_count: 0,
      symbol_count: 0,
      chunk_count: 0,
      relation_count: 0,
      resolved_count: 0,
      ambiguous_count: 0,
      unresolved_count: 0,
      commit_sha: null,
      error_message: null,
      started_at: null,
      finished_at: null,
      stats: {},
      created_at: "2026-12-08T10:00:00Z",
    });

    const onOpenChange = vi.fn();
    render(<AddWorkspaceDialog open onOpenChange={onOpenChange} />, { wrapper: createWrapper() });

    // 默认直接调用 scope="all" 列出本机磁盘，且弹窗内不再显示「信任的根目录」区块
    await waitFor(() => {
      expect(fsListSpy).toHaveBeenCalledWith(undefined, "all");
    });
    expect(await screen.findByRole("button", { name: "E:\\" })).toBeInTheDocument();
    expect(screen.queryByText("信任的根目录")).not.toBeInTheDocument();

    // 在地址栏输入目标空目录并点击「前往」
    const pathBox = screen.getByPlaceholderText(/输入或粘贴目录路径/);
    await user.clear(pathBox);
    await user.type(pathBox, "E:\\Projects\\empty_proj");
    await user.click(screen.getByRole("button", { name: "前往" }));

    expect(await screen.findByText(/空目录也可以直接作为工作区接入/)).toBeInTheDocument();
    expect(screen.getByText(/未信任目录 · 接入时将确认/)).toBeInTheDocument();

    // 点击「接入并索引」后应弹出信任确认弹窗，而不是直接提交
    const connectBtn = screen.getByRole("button", { name: /接入并索引/ });
    expect(connectBtn).toBeEnabled();
    await user.click(connectBtn);
    expect(createSpy).not.toHaveBeenCalled();

    expect(await screen.findByText("信任此目录并接入？")).toBeInTheDocument();
    const trustParentCheckbox = screen.getByRole("checkbox");
    await user.click(trustParentCheckbox);
    await user.click(screen.getByRole("button", { name: "信任并接入" }));

    await waitFor(() => {
      expect(createSpy).toHaveBeenCalledWith({
        path: "E:\\Projects\\empty_proj",
        name: undefined,
        trust_root: true,
        trust_parent: true,
      });
    });
    expect(execTrustSpy).toHaveBeenCalledWith("ws-new", true);
  });

  it("本地目录默认勾选「信任此工作区」；切到 Git 仓库默认不勾选，且支持手动切换", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "fsList").mockResolvedValue({
      path: "D:\\Projects\\demo",
      parent: "D:\\Projects",
      entries: [],
      truncated: false,
      trusted: true,
      can_browse_all: true,
      is_fs_root: false,
    });
    const createLocalSpy = vi
      .spyOn(api, "createLocalWorkspace")
      .mockResolvedValue(makeWorkspace({ id: "ws-local-untrusted" }));
    const cloneSpy = vi
      .spyOn(api, "cloneWorkspace")
      .mockResolvedValue(makeWorkspace({ id: "ws-git-1", source_type: "git" }));
    const execTrustSpy = vi
      .spyOn(api, "setExecTrust")
      .mockResolvedValue({ trusted: true, global_allow: false });
    vi.spyOn(api, "startIndex").mockRejectedValue(new Error("skip"));

    const { rerender } = render(<AddWorkspaceDialog open onOpenChange={vi.fn()} />, {
      wrapper: createWrapper(),
    });

    const trustCheckbox = await screen.findByTestId("exec-trust-checkbox");
    expect(trustCheckbox).toBeChecked();

    // 1. 切换到 Git 仓库 Tab 后自动变为不勾选，直接克隆不应授予信任
    await user.click(screen.getByRole("button", { name: /Git 仓库/ }));
    expect(screen.getByTestId("exec-trust-checkbox")).not.toBeChecked();

    await user.type(screen.getByPlaceholderText(/spring-petclinic/), "https://github.com/org/repo.git");
    await user.click(screen.getByRole("button", { name: /克隆并索引/ }));
    await waitFor(() => {
      expect(cloneSpy).toHaveBeenCalledTimes(1);
    });
    expect(execTrustSpy).not.toHaveBeenCalled();

    // 2. 重新打开弹窗切到本地目录，手动取消勾选后再接入也不授予信任
    rerender(<AddWorkspaceDialog open={false} onOpenChange={vi.fn()} />);
    rerender(<AddWorkspaceDialog open onOpenChange={vi.fn()} />);

    const localCheckbox = await screen.findByTestId("exec-trust-checkbox");
    expect(localCheckbox).toBeChecked();
    await user.click(localCheckbox);
    expect(localCheckbox).not.toBeChecked();
    await user.click(screen.getByRole("button", { name: /接入并索引/ }));
    await waitFor(() => {
      expect(createLocalSpy).toHaveBeenCalledTimes(1);
    });
    expect(execTrustSpy).not.toHaveBeenCalled();
  });

  it("停留在磁盘根目录时禁用接入按钮", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "fsList").mockImplementation(async (path) => {
      if (path === "D:\\") {
        return {
          path: "D:\\",
          parent: null,
          entries: [{ name: "Develop", path: "D:\\Develop", is_dir: true, size_bytes: 0, language: null, has_children: true }],
          truncated: false,
          trusted: false,
          can_browse_all: true,
          is_fs_root: true,
        };
      }
      return {
        path: "",
        parent: null,
        entries: [{ name: "D:\\", path: "D:\\", is_dir: true, size_bytes: 0, language: null, has_children: true }],
        truncated: false,
        trusted: false,
        can_browse_all: true,
        is_fs_root: false,
      };
    });

    render(<AddWorkspaceDialog open onOpenChange={vi.fn()} />, { wrapper: createWrapper() });

    const driveEntry = await screen.findByRole("button", { name: "D:\\" });
    await user.click(driveEntry);

    expect(await screen.findByText(/请选择具体子目录，不能使用磁盘根目录/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /接入并索引/ })).toBeDisabled();
  });
});

describe("TrustedRootsSection", () => {
  it("展示来源徽章，支持添加和移除可编辑信任根目录，只读目录不可删除", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "fsRoots").mockResolvedValue([
      { path: "D:\\Develop", label: "Develop", source: "env", removable: false },
      { path: "E:\\Projects", label: "Projects", source: "trusted", removable: true },
    ]);
    vi.spyOn(api, "fsList").mockResolvedValue({
      path: "",
      parent: null,
      entries: [],
      truncated: false,
      trusted: true,
      can_browse_all: true,
      is_fs_root: false,
    });
    const addSpy = vi.spyOn(api, "addFsRoot").mockResolvedValue({
      path: "F:\\Sandbox",
      label: "Sandbox",
      source: "trusted",
      removable: true,
    });
    const removeSpy = vi.spyOn(api, "removeFsRoot").mockResolvedValue(undefined);

    render(<TrustedRootsSection />, { wrapper: createWrapper() });

    expect(await screen.findByText("D:\\Develop")).toBeInTheDocument();
    expect(screen.getByText("E:\\Projects")).toBeInTheDocument();
    expect(screen.getByText("环境变量")).toBeInTheDocument();
    expect(screen.getByText("已信任")).toBeInTheDocument();

    // env 根目录无删除按钮，trusted 根目录有删除按钮
    expect(screen.queryByRole("button", { name: "移除 D:\\Develop" })).not.toBeInTheDocument();
    const removeBtn = screen.getByRole("button", { name: "移除 E:\\Projects" });
    await user.click(removeBtn);
    await waitFor(() => {
      expect(removeSpy).toHaveBeenCalledWith("E:\\Projects");
    });

    // 添加新根目录
    const input = screen.getByPlaceholderText(/输入要信任的本机目录绝对路径/);
    await user.type(input, "F:\\Sandbox");
    await user.click(screen.getByRole("button", { name: /添加根目录/ }));
    await waitFor(() => {
      expect(addSpy).toHaveBeenCalledWith("F:\\Sandbox");
    });
  });
});
