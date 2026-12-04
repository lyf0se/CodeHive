import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useLocaleStore } from "@/i18n";
import { api } from "@/lib/api";
import type {
  OAuthDeviceStart,
  OAuthExchangeOut,
  OAuthPkceStart,
  OAuthProviderView,
  OAuthStatus,
} from "@/lib/api";
import { OAuthLoginSection } from "./OAuthLoginSection";

vi.mock("@/lib/api", () => ({
  api: {
    oauthProviders: vi.fn(),
    oauthStatus: vi.fn(),
    oauthDeviceStart: vi.fn(),
    oauthDevicePoll: vi.fn(),
    oauthPkceStart: vi.fn(),
    oauthPkceExchange: vi.fn(),
  },
}));

const mockedProviders = vi.mocked(api.oauthProviders);
const mockedStatus = vi.mocked(api.oauthStatus);
const mockedDeviceStart = vi.mocked(api.oauthDeviceStart);
const mockedDevicePoll = vi.mocked(api.oauthDevicePoll);
const mockedPkceStart = vi.mocked(api.oauthPkceStart);
const mockedPkceExchange = vi.mocked(api.oauthPkceExchange);

const GITHUB: OAuthProviderView = {
  id: "github-copilot",
  label: "GitHub Copilot",
  flow: "device_code",
  scopes: ["read:user"],
  redirect_uri: "",
  configured: true,
};

const OPENAI: OAuthProviderView = {
  id: "openai",
  label: "OpenAI",
  flow: "pkce",
  scopes: ["openid", "profile"],
  redirect_uri: "http://localhost:1455/auth/callback",
  configured: true,
};

const ANTHROPIC: OAuthProviderView = {
  id: "anthropic",
  label: "Anthropic",
  flow: "pkce",
  scopes: [],
  redirect_uri: "https://console.anthropic.com/oauth/code/callback",
  configured: false,
};

const DEVICE_START: OAuthDeviceStart = {
  provider: "github-copilot",
  device_code: "device-code-1",
  user_code: "ABCD-1234",
  verification_uri: "https://github.com/login/device",
  verification_uri_complete: "https://github.com/login/device?user_code=ABCD-1234",
  expires_in: 900,
  interval: 5,
};

const PKCE_START = {
  provider: "openai",
  authorize_url: "https://auth.openai.com/oauth/authorize?client_id=demo",
  state: "state-1",
  code_verifier: "verifier-1",
  redirect_uri: "http://localhost:1455/auth/callback",
  expires_in: 600,
};

const DISCONNECTED: OAuthStatus = {
  auth_type: "oauth",
  provider: "",
  has_token: false,
  token_hint: null,
  expires_at: null,
  scope: "",
  configured: false,
  refresher_available: false,
};

const CONNECTED: OAuthStatus = {
  auth_type: "oauth",
  provider: "github-copilot",
  has_token: true,
  token_hint: "gho_••••1234",
  expires_at: 4_102_444_800,
  scope: "read:user",
  configured: true,
  refresher_available: true,
};

function createClient() {
  return new QueryClient({
    defaultOptions: {
      queries: { retry: false, gcTime: 0 },
      mutations: { retry: false },
    },
  });
}

function renderSection(preferredProvider = "github-copilot", client = createClient()) {
  const result = render(
    <QueryClientProvider client={client}>
      <OAuthLoginSection preferredProvider={preferredProvider} />
    </QueryClientProvider>,
  );
  return {
    ...result,
    client,
    /** 以新的 preferredProvider 重新渲染同一个组件实例。 */
    rerenderProvider: (next?: string) =>
      result.rerender(
        <QueryClientProvider client={client}>
          <OAuthLoginSection preferredProvider={next} />
        </QueryClientProvider>,
      ),
  };
}

/** 在 act 中推进假定时器并冲掉 React Query 的微任务通知。 */
async function flush(ms = 0) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.useRealTimers();
  useLocaleStore.setState({ locale: "zh" });
  mockedProviders.mockResolvedValue([GITHUB, OPENAI, ANTHROPIC]);
  mockedStatus.mockResolvedValue(DISCONNECTED);
});

afterEach(() => {
  vi.useRealTimers();
});

describe("OAuthLoginSection · 供应商与连接状态", () => {
  it("渲染供应商列表，未配置项置灰并提示，切换供应商切换登录流程", async () => {
    renderSection("github-copilot");

    expect(await screen.findByTestId("oauth-provider-github-copilot")).toBeInTheDocument();
    expect(screen.getByTestId("oauth-provider-openai")).toBeInTheDocument();

    const unconfigured = screen.getByTestId("oauth-provider-anthropic");
    expect(unconfigured).toBeDisabled();
    expect(unconfigured).toHaveTextContent("未配置");
    expect(unconfigured).toHaveTextContent("未配置 OAuth 客户端，暂不可用");

    // 默认选中当前套餐供应商，展示 Device Code 发起按钮
    expect(screen.getByTestId("oauth-device-start-btn")).toBeInTheDocument();

    // 切换到 PKCE 供应商
    fireEvent.click(screen.getByTestId("oauth-provider-openai"));
    expect(screen.getByTestId("oauth-pkce-start-btn")).toBeInTheDocument();
    expect(screen.queryByTestId("oauth-device-start-btn")).not.toBeInTheDocument();
    expect(screen.getByText("授权范围：openid, profile")).toBeInTheDocument();
  });

  it("展示已连接状态且只暴露 token_hint，不展示明文令牌", async () => {
    mockedStatus.mockResolvedValue(CONNECTED);

    renderSection();

    expect(await screen.findByTestId("oauth-status-state")).toHaveTextContent("已连接");
    expect(screen.getByTestId("oauth-token-hint")).toHaveTextContent("令牌: gho_••••1234");
    expect(screen.getByText(/Scope: read:user/)).toBeInTheDocument();
    expect(screen.getByText(/自动刷新: 支持/)).toBeInTheDocument();
    expect(screen.queryByText("gho_plain_secret_token")).not.toBeInTheDocument();
  });

  it("按轮询间隔刷新令牌状态并自动标记到期", async () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-01-01T00:00:00Z"));
    mockedStatus.mockResolvedValue({
      ...CONNECTED,
      expires_at: Math.floor(Date.now() / 1000) + 10,
    });

    renderSection();
    await flush();

    expect(screen.getByTestId("oauth-expiry")).not.toHaveTextContent("已过期");

    // 30 秒后触发状态轻量刷新，到期标记随最近刷新时间自动更新
    await flush(30_000);
    await flush();
    expect(mockedStatus).toHaveBeenCalledTimes(2);
    expect(screen.getByTestId("oauth-expiry")).toHaveTextContent("已过期");
  });

  it("供应商列表加载失败时展示错误与重试入口", async () => {
    mockedProviders.mockRejectedValueOnce(new Error("providers down")).mockResolvedValue([]);

    renderSection();

    expect(await screen.findByText(/无法加载 OAuth 供应商列表 · providers down/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "重试" }));
    await waitFor(() => expect(mockedProviders).toHaveBeenCalledTimes(2));
    expect(await screen.findByText("当前没有可用的 OAuth 供应商")).toBeInTheDocument();
  });
});

describe("OAuthLoginSection · Device Code 轮询状态机", () => {
  it("按 interval 轮询并处理 pending → slow_down → authorized，成功后刷新状态", async () => {
    vi.useFakeTimers();
    mockedDeviceStart.mockResolvedValue(DEVICE_START);
    mockedDevicePoll
      .mockResolvedValueOnce({ status: "pending", provider: "github-copilot" })
      .mockResolvedValueOnce({
        status: "slow_down",
        provider: "github-copilot",
        interval: 10,
        detail: "slow down",
      })
      .mockResolvedValueOnce({
        status: "authorized",
        provider: "github-copilot",
        expires_at: 4_102_444_800,
        scope: "read:user",
      });
    mockedStatus.mockResolvedValueOnce(DISCONNECTED).mockResolvedValue(CONNECTED);

    renderSection("github-copilot");
    await flush();

    fireEvent.click(screen.getByTestId("oauth-device-start-btn"));
    await flush();

    expect(mockedDeviceStart).toHaveBeenCalledWith({ provider: "github-copilot" });
    expect(screen.getByTestId("oauth-user-code")).toHaveTextContent("ABCD-1234");
    expect(screen.getByText("https://github.com/login/device")).toBeInTheDocument();
    expect(screen.getByTestId("oauth-copy-uri-btn")).toBeInTheDocument();
    expect(screen.getByTestId("oauth-open-link")).toHaveAttribute(
      "href",
      "https://github.com/login/device?user_code=ABCD-1234",
    );
    expect(screen.getByTestId("oauth-open-link")).toHaveAttribute(
      "rel",
      "noopener noreferrer",
    );
    expect(screen.getByText("等待你在浏览器中完成授权…")).toBeInTheDocument();

    // 第一次轮询：pending，继续按 5 秒间隔
    await flush(5000);
    expect(mockedDevicePoll).toHaveBeenCalledTimes(1);
    expect(mockedDevicePoll).toHaveBeenLastCalledWith({
      provider: "github-copilot",
      device_code: "device-code-1",
    });

    // 第二次轮询：slow_down，间隔提升到 10 秒
    await flush(5000);
    expect(mockedDevicePoll).toHaveBeenCalledTimes(2);
    expect(screen.getByText("授权服务要求放慢轮询，已自动调整间隔…")).toBeInTheDocument();

    // 5 秒内不应发起第三次轮询
    await flush(5000);
    expect(mockedDevicePoll).toHaveBeenCalledTimes(2);

    // 再等 5 秒触发第三次轮询：authorized
    await flush(5000);
    expect(mockedDevicePoll).toHaveBeenCalledTimes(3);
    expect(screen.getByTestId("oauth-device-authorized")).toBeInTheDocument();

    // 授权成功后刷新 /oauth/status，并展示连接状态
    await flush();
    expect(mockedStatus).toHaveBeenCalledTimes(2);
    expect(screen.getByTestId("oauth-status-state")).toHaveTextContent("已连接");
    expect(screen.getByTestId("oauth-token-hint")).toHaveTextContent("gho_••••1234");

    // 终态后不再继续轮询
    await flush(30_000);
    expect(mockedDevicePoll).toHaveBeenCalledTimes(3);
  });

  it("expired 状态停止轮询并提示重新发起", async () => {
    vi.useFakeTimers();
    mockedDeviceStart.mockResolvedValue(DEVICE_START);
    mockedDevicePoll.mockResolvedValue({
      status: "expired",
      provider: "github-copilot",
      detail: "expired_token",
    });

    renderSection();
    await flush();
    fireEvent.click(screen.getByTestId("oauth-device-start-btn"));
    await flush();
    await flush(5000);

    expect(screen.getByTestId("oauth-device-expired")).toHaveTextContent("设备码已过期");
    expect(screen.getByTestId("oauth-device-retry-btn")).toBeInTheDocument();

    await flush(30_000);
    expect(mockedDevicePoll).toHaveBeenCalledTimes(1);
  });

  it("denied 状态停止轮询并提示授权被拒绝", async () => {
    vi.useFakeTimers();
    mockedDeviceStart.mockResolvedValue(DEVICE_START);
    mockedDevicePoll.mockResolvedValue({ status: "denied", provider: "github-copilot" });

    renderSection();
    await flush();
    fireEvent.click(screen.getByTestId("oauth-device-start-btn"));
    await flush();
    await flush(5000);

    expect(screen.getByTestId("oauth-device-denied")).toHaveTextContent("授权已被拒绝");

    await flush(30_000);
    expect(mockedDevicePoll).toHaveBeenCalledTimes(1);
  });

  it("本地等待超时后停止轮询并提示超时", async () => {
    vi.useFakeTimers();
    mockedDeviceStart.mockResolvedValue({ ...DEVICE_START, expires_in: 3, interval: 5 });
    mockedDevicePoll.mockResolvedValue({ status: "pending", provider: "github-copilot" });

    renderSection();
    await flush();
    fireEvent.click(screen.getByTestId("oauth-device-start-btn"));
    await flush();

    await flush(5000);

    expect(mockedDevicePoll).not.toHaveBeenCalled();
    expect(screen.getByTestId("oauth-device-timeout")).toHaveTextContent("登录等待超时");
  });

  it("取消登录与组件卸载都会清理轮询定时器", async () => {
    vi.useFakeTimers();
    mockedDeviceStart.mockResolvedValue(DEVICE_START);
    mockedDevicePoll.mockResolvedValue({ status: "pending", provider: "github-copilot" });

    const first = renderSection();
    await flush();
    fireEvent.click(screen.getByTestId("oauth-device-start-btn"));
    await flush();
    fireEvent.click(screen.getByTestId("oauth-device-cancel-btn"));
    await flush(30_000);
    expect(mockedDevicePoll).not.toHaveBeenCalled();
    first.unmount();

    const second = renderSection();
    await flush();
    fireEvent.click(screen.getByTestId("oauth-device-start-btn"));
    await flush();
    second.unmount();
    await flush(30_000);
    expect(mockedDevicePoll).not.toHaveBeenCalled();
  });

  it("取消后迟到的轮询响应不会写回状态", async () => {
    vi.useFakeTimers();
    mockedDeviceStart.mockResolvedValue(DEVICE_START);
    let resolvePoll!: (value: OAuthExchangeOut) => void;
    mockedDevicePoll.mockReturnValue(
      new Promise<OAuthExchangeOut>((resolve) => {
        resolvePoll = resolve;
      }),
    );

    renderSection();
    await flush();
    fireEvent.click(screen.getByTestId("oauth-device-start-btn"));
    await flush();
    await flush(5000);
    expect(mockedDevicePoll).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByTestId("oauth-device-cancel-btn"));
    await act(async () => {
      resolvePoll({ status: "authorized", provider: "github-copilot" });
      await Promise.resolve();
    });
    await flush();

    // 守卫应丢弃迟到结果：不触发状态刷新，也不出现授权成功 UI
    expect(mockedStatus).toHaveBeenCalledTimes(1);
    expect(screen.queryByTestId("oauth-device-authorized")).not.toBeInTheDocument();
  });

  it("发起失败与轮询失败均展示错误提示", async () => {
    mockedDeviceStart.mockRejectedValueOnce(new Error("device start boom"));
    const first = renderSection();
    fireEvent.click(await screen.findByTestId("oauth-device-start-btn"));
    expect(await screen.findByTestId("oauth-device-start-error")).toHaveTextContent(
      "无法发起 Device Code 登录 · device start boom",
    );
    first.unmount();

    vi.useFakeTimers();
    mockedDeviceStart.mockResolvedValue(DEVICE_START);
    mockedDevicePoll.mockRejectedValue(new Error("poll boom"));
    renderSection();
    await flush();
    fireEvent.click(screen.getByTestId("oauth-device-start-btn"));
    await flush();
    await flush(5000);
    expect(screen.getByTestId("oauth-device-poll-error")).toHaveTextContent(
      "轮询授权状态失败 · poll boom",
    );
  });
});

describe("OAuthLoginSection · PKCE 授权码流程", () => {
  it("发起后打开授权页，提交授权码并兑换令牌，随后刷新状态", async () => {
    // noopener 下 window.open 可能返回 null，流程不应依赖返回值
    const openSpy = vi.spyOn(window, "open").mockReturnValue(null);
    mockedPkceStart.mockResolvedValue(PKCE_START);
    mockedPkceExchange.mockResolvedValue({
      status: "authorized",
      provider: "openai",
      expires_at: 4_102_444_800,
      scope: "openid profile",
    });
    mockedStatus.mockResolvedValueOnce(DISCONNECTED).mockResolvedValue({
      ...CONNECTED,
      provider: "openai",
      token_hint: "sk-oauth-••••9999",
      scope: "openid profile",
    });

    renderSection("openai");

    fireEvent.click(await screen.findByTestId("oauth-pkce-start-btn"));
    await waitFor(() =>
      expect(openSpy).toHaveBeenCalledWith(
        PKCE_START.authorize_url,
        "_blank",
        "noopener,noreferrer",
      ),
    );
    expect(mockedPkceStart).toHaveBeenCalledWith({ provider: "openai" });
    expect(await screen.findByTestId("oauth-pkce-panel")).toBeInTheDocument();
    expect(screen.getByTestId("oauth-pkce-authorize-link")).toHaveAttribute(
      "href",
      PKCE_START.authorize_url,
    );
    expect(screen.getByTestId("oauth-pkce-authorize-link")).toHaveAttribute(
      "rel",
      "noopener noreferrer",
    );

    fireEvent.change(screen.getByTestId("oauth-pkce-code-input"), {
      target: { value: "auth-code-xyz" },
    });
    fireEvent.click(screen.getByTestId("oauth-pkce-exchange-btn"));

    await waitFor(() =>
      expect(mockedPkceExchange).toHaveBeenCalledWith({
        provider: "openai",
        code: "auth-code-xyz",
        code_verifier: "verifier-1",
        redirect_uri: "http://localhost:1455/auth/callback",
        state: "state-1",
      }),
    );
    expect(await screen.findByTestId("oauth-pkce-authorized")).toBeInTheDocument();
    await waitFor(() => expect(mockedStatus).toHaveBeenCalledTimes(2));
    expect(await screen.findByTestId("oauth-token-hint")).toHaveTextContent("sk-oauth-••••9999");
  });

  it("兑换失败后标记会话失效，展示重新发起并禁止继续提交旧 state", async () => {
    vi.spyOn(window, "open").mockReturnValue({} as Window);
    mockedPkceStart.mockResolvedValue(PKCE_START);
    mockedPkceExchange.mockRejectedValue(new Error("invalid_grant"));

    renderSection("openai");
    fireEvent.click(await screen.findByTestId("oauth-pkce-start-btn"));
    fireEvent.change(await screen.findByTestId("oauth-pkce-code-input"), {
      target: { value: "bad-code" },
    });
    fireEvent.click(screen.getByTestId("oauth-pkce-exchange-btn"));

    // 兑换失败：state 已被后端一次性消费，展示错误与失效提示
    expect(await screen.findByTestId("oauth-pkce-invalidated")).toHaveTextContent(
      "授权码兑换失败 · invalid_grant",
    );
    expect(
      screen.getByText("授权会话已失效（state 已被使用），请重新发起登录。"),
    ).toBeInTheDocument();
    // 旧 state 不可重放：输入框与兑换按钮不再出现
    expect(screen.queryByTestId("oauth-pkce-code-input")).not.toBeInTheDocument();
    expect(screen.queryByTestId("oauth-pkce-exchange-btn")).not.toBeInTheDocument();
    expect(mockedPkceExchange).toHaveBeenCalledTimes(1);

    // 重新发起会申请新的 state 并恢复输入流程
    mockedPkceStart.mockResolvedValue({ ...PKCE_START, state: "state-2" });
    fireEvent.click(screen.getByTestId("oauth-pkce-retry-btn"));
    expect(await screen.findByTestId("oauth-pkce-code-input")).toBeInTheDocument();
    expect(mockedPkceExchange).toHaveBeenCalledTimes(1);
  });

  it("PKCE 发起失败时展示错误提示", async () => {
    mockedPkceStart.mockRejectedValue(new Error("pkce start boom"));

    renderSection("openai");
    fireEvent.click(await screen.findByTestId("oauth-pkce-start-btn"));

    expect(await screen.findByTestId("oauth-pkce-start-error")).toHaveTextContent(
      "无法发起 PKCE 登录 · pkce start boom",
    );
  });
});

describe("OAuthLoginSection · 外链协议白名单", () => {
  it("Device 验证地址非 http/https 时显示错误且不渲染链接", async () => {
    vi.useFakeTimers();
    mockedDeviceStart.mockResolvedValue({
      ...DEVICE_START,
      verification_uri: "javascript:alert(1)",
      verification_uri_complete: "data:text/html,<script>alert(1)</script>",
    });
    mockedDevicePoll.mockResolvedValue({ status: "pending", provider: "github-copilot" });

    renderSection();
    await flush();
    fireEvent.click(screen.getByTestId("oauth-device-start-btn"));
    await flush();

    expect(screen.queryByTestId("oauth-open-link")).not.toBeInTheDocument();
    expect(screen.getByTestId("oauth-device-invalid-link")).toHaveTextContent(
      "授权链接无效（仅支持 http/https），已阻止打开",
    );
  });

  it("Device complete 地址非法时回退到合法的验证地址", async () => {
    vi.useFakeTimers();
    mockedDeviceStart.mockResolvedValue({
      ...DEVICE_START,
      verification_uri: "https://github.com/login/device",
      verification_uri_complete: "ftp://evil.example/authorize",
    });
    mockedDevicePoll.mockResolvedValue({ status: "pending", provider: "github-copilot" });

    renderSection();
    await flush();
    fireEvent.click(screen.getByTestId("oauth-device-start-btn"));
    await flush();

    expect(screen.getByTestId("oauth-open-link")).toHaveAttribute(
      "href",
      "https://github.com/login/device",
    );
    expect(screen.queryByTestId("oauth-device-invalid-link")).not.toBeInTheDocument();
  });

  it("PKCE 授权地址非 http/https 时不弹窗并显示错误", async () => {
    const openSpy = vi.spyOn(window, "open").mockReturnValue(null);
    mockedPkceStart.mockResolvedValue({
      ...PKCE_START,
      authorize_url: "javascript:alert(document.cookie)",
    });

    renderSection("openai");
    fireEvent.click(await screen.findByTestId("oauth-pkce-start-btn"));

    expect(await screen.findByTestId("oauth-pkce-panel")).toBeInTheDocument();
    expect(openSpy).not.toHaveBeenCalled();
    expect(screen.queryByTestId("oauth-pkce-authorize-link")).not.toBeInTheDocument();
    expect(screen.getByTestId("oauth-pkce-invalid-link")).toHaveTextContent(
      "授权链接无效（仅支持 http/https），已阻止打开",
    );
  });
});

describe("OAuthLoginSection · 竞态与外部状态同步", () => {
  it("切换供应商后迟到的 Device 发起响应不会写回状态或启动轮询", async () => {
    vi.useFakeTimers();
    let resolveStart!: (value: OAuthDeviceStart) => void;
    mockedDeviceStart.mockReturnValue(
      new Promise<OAuthDeviceStart>((resolve) => {
        resolveStart = resolve;
      }),
    );
    mockedDevicePoll.mockResolvedValue({ status: "pending", provider: "github-copilot" });

    renderSection("github-copilot");
    await flush();
    fireEvent.click(screen.getByTestId("oauth-device-start-btn"));
    await flush();

    // 响应尚未返回时切到 PKCE 供应商，使会话纪元推进
    fireEvent.click(screen.getByTestId("oauth-provider-openai"));
    await act(async () => {
      resolveStart(DEVICE_START);
      await Promise.resolve();
    });
    await flush();

    expect(screen.queryByTestId("oauth-device-panel")).not.toBeInTheDocument();
    expect(screen.getByTestId("oauth-pkce-start-btn")).toBeInTheDocument();
    await flush(30_000);
    expect(mockedDevicePoll).not.toHaveBeenCalled();
  });

  it("切换供应商后迟到的 PKCE 发起响应不会弹窗或写回状态", async () => {
    const openSpy = vi.spyOn(window, "open").mockReturnValue(null);
    let resolveStart!: (value: OAuthPkceStart) => void;
    mockedPkceStart.mockReturnValue(
      new Promise<OAuthPkceStart>((resolve) => {
        resolveStart = resolve;
      }),
    );

    renderSection("openai");
    fireEvent.click(await screen.findByTestId("oauth-pkce-start-btn"));

    fireEvent.click(screen.getByTestId("oauth-provider-github-copilot"));
    await act(async () => {
      resolveStart(PKCE_START);
      await Promise.resolve();
    });

    expect(openSpy).not.toHaveBeenCalled();
    await waitFor(() =>
      expect(screen.getByTestId("oauth-device-start-btn")).toBeInTheDocument(),
    );
    expect(screen.queryByTestId("oauth-pkce-panel")).not.toBeInTheDocument();
  });

  it("外部 preferredProvider 变化时切换到对应已配置供应商", async () => {
    const view = renderSection("github-copilot");
    expect(await screen.findByTestId("oauth-device-start-btn")).toBeInTheDocument();

    view.rerenderProvider("openai");

    await waitFor(() =>
      expect(screen.getByTestId("oauth-pkce-start-btn")).toBeInTheDocument(),
    );
    expect(screen.queryByTestId("oauth-device-start-btn")).not.toBeInTheDocument();
  });

  it("PKCE 提示中的“上方链接”对应实际位于其上方的授权链接", async () => {
    vi.spyOn(window, "open").mockReturnValue(null);
    mockedPkceStart.mockResolvedValue(PKCE_START);

    renderSection("openai");
    fireEvent.click(await screen.findByTestId("oauth-pkce-start-btn"));

    const link = await screen.findByTestId("oauth-pkce-authorize-link");
    const hint = screen.getByText(/请点击上方链接/);
    // hint 必须出现在链接之后，文案“上方链接”才与实际布局一致
    expect(
      link.compareDocumentPosition(hint) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
  });

  it("切换语言不会重置 Device 轮询倒计时", async () => {
    vi.useFakeTimers();
    mockedDeviceStart.mockResolvedValue(DEVICE_START);
    mockedDevicePoll.mockResolvedValue({ status: "pending", provider: "github-copilot" });

    renderSection();
    await flush();
    fireEvent.click(screen.getByTestId("oauth-device-start-btn"));
    await flush();

    // 倒计时推进 3 秒后切换语言：t 变化不应重启轮询 effect
    await flush(3000);
    await act(async () => {
      useLocaleStore.setState({ locale: "en" });
    });
    await flush(2000);

    expect(mockedDevicePoll).toHaveBeenCalledTimes(1);
  });

  it("PKCE 登录成功后同时失效令牌状态与注册表、健康、配置查询", async () => {
    vi.spyOn(window, "open").mockReturnValue(null);
    mockedPkceStart.mockResolvedValue(PKCE_START);
    mockedPkceExchange.mockResolvedValue({ status: "authorized", provider: "openai" });

    // 这些查询在本测试中没有 observer，gcTime 设为永久以免缓存被立即回收。
    const client = new QueryClient({
      defaultOptions: {
        queries: { retry: false, gcTime: Infinity },
        mutations: { retry: false },
      },
    });
    client.setQueryData(["ai-registry"], { providers: [] });
    client.setQueryData(["health"], { status: "ok" });
    client.setQueryData(["ai-config"], { llm: {} });

    renderSection("openai", client);
    fireEvent.click(await screen.findByTestId("oauth-pkce-start-btn"));
    fireEvent.change(await screen.findByTestId("oauth-pkce-code-input"), {
      target: { value: "good-code" },
    });
    fireEvent.click(screen.getByTestId("oauth-pkce-exchange-btn"));

    expect(await screen.findByTestId("oauth-pkce-authorized")).toBeInTheDocument();
    await waitFor(() => expect(mockedStatus.mock.calls.length).toBeGreaterThanOrEqual(2));
    expect(client.getQueryState(["ai-registry"])?.isInvalidated).toBe(true);
    expect(client.getQueryState(["health"])?.isInvalidated).toBe(true);
    expect(client.getQueryState(["ai-config"])?.isInvalidated).toBe(true);
  });
});

describe("OAuthLoginSection · 回调地址解析与迟到错误隔离", () => {
  it("粘贴完整回调 URL 时提取 code，并以当前会话 state 兑换", async () => {
    vi.spyOn(window, "open").mockReturnValue(null);
    mockedPkceStart.mockResolvedValue(PKCE_START);
    mockedPkceExchange.mockResolvedValue({ status: "authorized", provider: "openai" });

    renderSection("openai");
    fireEvent.click(await screen.findByTestId("oauth-pkce-start-btn"));
    fireEvent.change(await screen.findByTestId("oauth-pkce-code-input"), {
      target: {
        value: "http://localhost:1455/auth/callback?code=parsed-code&state=state-1",
      },
    });
    fireEvent.click(screen.getByTestId("oauth-pkce-exchange-btn"));

    await waitFor(() =>
      expect(mockedPkceExchange).toHaveBeenCalledWith({
        provider: "openai",
        code: "parsed-code",
        code_verifier: "verifier-1",
        redirect_uri: "http://localhost:1455/auth/callback",
        state: "state-1",
      }),
    );
    expect(await screen.findByTestId("oauth-pkce-authorized")).toBeInTheDocument();
  });

  it("回调 URL 的 state 与会话不一致时给出可读错误且不发起兑换", async () => {
    vi.spyOn(window, "open").mockReturnValue(null);
    mockedPkceStart.mockResolvedValue(PKCE_START);

    renderSection("openai");
    fireEvent.click(await screen.findByTestId("oauth-pkce-start-btn"));
    fireEvent.change(await screen.findByTestId("oauth-pkce-code-input"), {
      target: {
        value: "http://localhost:1455/auth/callback?code=someone-else&state=state-other",
      },
    });
    fireEvent.click(screen.getByTestId("oauth-pkce-exchange-btn"));

    expect(await screen.findByTestId("oauth-pkce-code-error")).toHaveTextContent(
      "回调地址中的 state 与当前登录会话不匹配",
    );
    expect(mockedPkceExchange).not.toHaveBeenCalled();
    // 解析失败不消费 state：输入框仍在，可修正后继续兑换。
    expect(screen.getByTestId("oauth-pkce-code-input")).toBeInTheDocument();
    expect(screen.queryByTestId("oauth-pkce-invalidated")).not.toBeInTheDocument();
  });

  it("非法回调 URL 与缺少 code 的回调地址分别给出可读错误", async () => {
    vi.spyOn(window, "open").mockReturnValue(null);
    mockedPkceStart.mockResolvedValue(PKCE_START);

    renderSection("openai");
    fireEvent.click(await screen.findByTestId("oauth-pkce-start-btn"));

    const input = await screen.findByTestId("oauth-pkce-code-input");
    fireEvent.change(input, {
      target: { value: "http://[::1/auth/callback?code=broken" },
    });
    fireEvent.click(screen.getByTestId("oauth-pkce-exchange-btn"));
    expect(await screen.findByTestId("oauth-pkce-code-error")).toHaveTextContent(
      "回调地址无法解析",
    );

    // 修改输入会清空上一次的本地错误。
    fireEvent.change(input, {
      target: { value: "https://callback.example/auth?state=state-1" },
    });
    expect(screen.queryByTestId("oauth-pkce-code-error")).not.toBeInTheDocument();
    fireEvent.click(screen.getByTestId("oauth-pkce-exchange-btn"));
    expect(await screen.findByTestId("oauth-pkce-code-error")).toHaveTextContent(
      "回调地址中缺少 code 参数",
    );
    expect(mockedPkceExchange).not.toHaveBeenCalled();
  });

  it("切换供应商并重新发起后，旧 Device 发起请求的迟到失败不会污染新流程", async () => {
    vi.useFakeTimers();
    let rejectFirst!: (error: Error) => void;
    mockedDeviceStart
      .mockImplementationOnce(
        () =>
          new Promise<OAuthDeviceStart>((_resolve, reject) => {
            rejectFirst = reject;
          }),
      )
      .mockResolvedValue(DEVICE_START);
    mockedDevicePoll.mockResolvedValue({ status: "pending", provider: "github-copilot" });

    renderSection("github-copilot");
    await flush();
    fireEvent.click(screen.getByTestId("oauth-device-start-btn"));
    await flush();

    // 第一个请求仍在途时切换供应商（推进纪元），再切回并重新发起。
    fireEvent.click(screen.getByTestId("oauth-provider-openai"));
    await flush();
    fireEvent.click(screen.getByTestId("oauth-provider-github-copilot"));
    await flush();
    fireEvent.click(screen.getByTestId("oauth-device-start-btn"));
    await flush();

    expect(mockedDeviceStart).toHaveBeenCalledTimes(2);
    expect(screen.getByTestId("oauth-user-code")).toHaveTextContent("ABCD-1234");

    // 旧请求迟到失败：不得显示错误，也不得覆盖新流程。
    await act(async () => {
      rejectFirst(new Error("stale device boom"));
      await Promise.resolve();
    });
    await flush();

    expect(screen.queryByTestId("oauth-device-start-error")).not.toBeInTheDocument();
    expect(screen.getByTestId("oauth-device-panel")).toBeInTheDocument();
    expect(screen.getByTestId("oauth-user-code")).toHaveTextContent("ABCD-1234");
  });

  it("旧的 PKCE 发起请求迟到失败，不会出现在后续空闲面板", async () => {
    vi.spyOn(window, "open").mockReturnValue(null);
    let rejectFirst!: (error: Error) => void;
    mockedPkceStart
      .mockImplementationOnce(
        () =>
          new Promise<OAuthPkceStart>((_resolve, reject) => {
            rejectFirst = reject;
          }),
      )
      .mockResolvedValue(PKCE_START);

    renderSection("openai");
    fireEvent.click(await screen.findByTestId("oauth-pkce-start-btn"));

    // 第一个请求在途时切到 Device 供应商再切回，最后重新发起并成功。
    fireEvent.click(screen.getByTestId("oauth-provider-github-copilot"));
    expect(await screen.findByTestId("oauth-device-start-btn")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("oauth-provider-openai"));
    fireEvent.click(await screen.findByTestId("oauth-pkce-start-btn"));
    expect(await screen.findByTestId("oauth-pkce-panel")).toBeInTheDocument();

    // 旧请求迟到失败后关闭当前会话：回到空闲面板时必须保持干净。
    await act(async () => {
      rejectFirst(new Error("stale pkce boom"));
      await Promise.resolve();
    });
    fireEvent.click(screen.getByTestId("oauth-pkce-cancel-btn"));

    expect(
      await screen.findByTestId("oauth-pkce-start-btn"),
    ).toBeInTheDocument();
    expect(screen.queryByTestId("oauth-pkce-start-error")).not.toBeInTheDocument();
  });

  it("取消并重新发起后，旧 PKCE 兑换请求的迟到失败不会标记新会话失效", async () => {
    vi.spyOn(window, "open").mockReturnValue(null);
    mockedPkceStart
      .mockResolvedValueOnce(PKCE_START)
      .mockResolvedValue({ ...PKCE_START, state: "state-2" });
    let rejectExchange!: (error: Error) => void;
    mockedPkceExchange.mockImplementationOnce(
      () =>
        new Promise<OAuthExchangeOut>((_resolve, reject) => {
          rejectExchange = reject;
        }),
    );

    renderSection("openai");
    fireEvent.click(await screen.findByTestId("oauth-pkce-start-btn"));
    fireEvent.change(await screen.findByTestId("oauth-pkce-code-input"), {
      target: { value: "first-code" },
    });
    fireEvent.click(screen.getByTestId("oauth-pkce-exchange-btn"));
    await waitFor(() => expect(mockedPkceExchange).toHaveBeenCalledTimes(1));

    // 兑换在途时取消，再重新发起新的 PKCE 会话（新 state）。
    fireEvent.click(screen.getByTestId("oauth-pkce-cancel-btn"));
    fireEvent.click(await screen.findByTestId("oauth-pkce-start-btn"));
    expect(await screen.findByTestId("oauth-pkce-code-input")).toBeInTheDocument();

    // 旧兑换请求迟到失败：不得把新会话标记为失效。
    await act(async () => {
      rejectExchange(new Error("stale exchange boom"));
      await Promise.resolve();
    });

    expect(screen.queryByTestId("oauth-pkce-invalidated")).not.toBeInTheDocument();
    expect(screen.getByTestId("oauth-pkce-code-input")).toBeInTheDocument();
    expect(screen.queryByTestId("oauth-pkce-code-error")).not.toBeInTheDocument();
  });
});

