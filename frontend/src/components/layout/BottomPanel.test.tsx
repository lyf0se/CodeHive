import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useConsoleStore } from "@/features/console/consoleStore";
import { useLocaleStore } from "@/i18n";
import { api } from "@/lib/api";

vi.mock("@/lib/api", () => ({
  api: {
    consoleInfo: vi.fn(),
    consoleStream: vi.fn(),
  },
}));

import { BottomPanel } from "./BottomPanel";

const mockedInfo = vi.mocked(api.consoleInfo);
const mockedStream = vi.mocked(api.consoleStream);

function renderPanel() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const onClose = vi.fn();
  render(
    <MemoryRouter>
      <QueryClientProvider client={client}>
        <BottomPanel workspaceId="ws-1" height={240} onClose={onClose} />
      </QueryClientProvider>
    </MemoryRouter>,
  );
  return { onClose };
}

beforeEach(() => {
  useLocaleStore.setState({ locale: "zh" });
  useConsoleStore.setState({ byWorkspace: {} });
  mockedInfo.mockResolvedValue({ shell: "PowerShell", version: "7.6.9", cwd: "C:/work" });
  mockedStream.mockImplementation(async (_id, _body, handlers) => {
    handlers.onMeta?.({ shell: "PowerShell", version: "7.6.9", cwd: "C:/work" });
    handlers.onOutput?.("hello\n", "stdout");
    handlers.onDone?.({
      exit_code: 0,
      cwd: "C:/work",
      duration_ms: 4,
      timed_out: false,
    });
  });
});

describe("BottomPanel terminal", () => {
  it("opens a local terminal with the default shell banner", async () => {
    renderPanel();
    expect(await screen.findByTestId("console-input")).toBeInTheDocument();
    expect(await screen.findByText(/PowerShell 7\.6\.9/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "本地" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "测试输出" })).not.toBeInTheDocument();
  });

  it("runs a command and renders its output", async () => {
    const user = userEvent.setup();
    renderPanel();
    const input = await screen.findByTestId("console-input");
    await user.type(input, "echo hello{Enter}");

    await waitFor(() =>
      expect(screen.getByTestId("console-output")).toHaveTextContent("hello"),
    );
    expect(screen.getByTestId("console-output")).toHaveTextContent("PS C:/work> echo hello");
    expect(mockedStream).toHaveBeenCalledWith(
      "ws-1",
      { command: "echo hello", cwd: "C:/work" },
      expect.anything(),
    );
  });

  it("recalls history with the up arrow", async () => {
    const user = userEvent.setup();
    renderPanel();
    const input = await screen.findByTestId("console-input");
    await user.type(input, "dir{Enter}");
    await waitFor(() => expect(input).not.toBeDisabled());

    await user.type(input, "{ArrowUp}");
    expect(input).toHaveValue("dir");
  });

  it("opens and closes terminal tabs", async () => {
    const user = userEvent.setup();
    renderPanel();
    await screen.findByTestId("console-input");

    await user.click(screen.getByRole("button", { name: "新建终端" }));
    expect(screen.getAllByRole("button", { name: "本地" })).toHaveLength(2);

    await user.click(screen.getAllByRole("button", { name: "关闭终端" })[0]);
    expect(screen.getAllByRole("button", { name: "本地" })).toHaveLength(1);
  });
});
