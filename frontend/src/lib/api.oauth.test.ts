import { afterEach, describe, expect, it, vi } from "vitest";

import { api } from "@/lib/api";

function jsonResponse(payload: unknown): Response {
  return new Response(JSON.stringify(payload), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
}

/** 取最近一次 fetch 调用的 URL 与初始化参数。 */
function lastFetchCall(fetchMock: ReturnType<typeof vi.fn>): [string, RequestInit] {
  return fetchMock.mock.calls[fetchMock.mock.calls.length - 1] as [string, RequestInit];
}

/**
 * 不 mock `@/lib/api`，直接断言 OAuth 相关接口的 URL / method / 请求体契约。
 *
 * 后端路由前缀为 `/api/ai/oauth/*`，这里锁死真实路径与字段名，
 * 防止前端改名或漏传必填字段后只在组件 mock 测试中“看起来通过”。
 */
describe("OAuth API 路径与请求体契约", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    window.localStorage.clear();
  });

  it("GET 供应商列表命中 /api/ai/oauth/providers", async () => {
    const payload = [
      {
        id: "github-copilot",
        label: "GitHub Copilot",
        flow: "device_code",
        scopes: ["read:user"],
        redirect_uri: "",
        configured: true,
      },
    ];
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse(payload));
    vi.stubGlobal("fetch", fetchMock);

    await expect(api.oauthProviders()).resolves.toEqual(payload);

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = lastFetchCall(fetchMock);
    expect(url).toBe("/api/ai/oauth/providers");
    expect(init?.method).toBeUndefined();
  });

  it("POST Device 发起命中 /device/start 且只传 provider", async () => {
    const payload = {
      provider: "github-copilot",
      device_code: "device-code-1",
      user_code: "ABCD-1234",
      verification_uri: "https://github.com/login/device",
      expires_in: 900,
      interval: 5,
    };
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse(payload));
    vi.stubGlobal("fetch", fetchMock);

    await expect(
      api.oauthDeviceStart({ provider: "github-copilot" }),
    ).resolves.toEqual(payload);

    const [url, init] = lastFetchCall(fetchMock);
    expect(url).toBe("/api/ai/oauth/device/start");
    expect(init?.method).toBe("POST");
    expect(JSON.parse(String(init?.body))).toEqual({ provider: "github-copilot" });
  });

  it("POST Device 轮询命中 /device/poll 且携带 device_code", async () => {
    const payload = { status: "pending", provider: "github-copilot" };
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse(payload));
    vi.stubGlobal("fetch", fetchMock);

    await expect(
      api.oauthDevicePoll({
        provider: "github-copilot",
        device_code: "device-code-1",
      }),
    ).resolves.toEqual(payload);

    const [url, init] = lastFetchCall(fetchMock);
    expect(url).toBe("/api/ai/oauth/device/poll");
    expect(init?.method).toBe("POST");
    expect(JSON.parse(String(init?.body))).toEqual({
      provider: "github-copilot",
      device_code: "device-code-1",
    });
  });

  it("POST PKCE 发起命中 /pkce/start", async () => {
    const payload = {
      provider: "openai",
      authorize_url: "https://auth.openai.com/oauth/authorize?client_id=demo",
      state: "state-1",
      code_verifier: "verifier-1",
      redirect_uri: "http://localhost:1455/auth/callback",
      expires_in: 600,
    };
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse(payload));
    vi.stubGlobal("fetch", fetchMock);

    await expect(api.oauthPkceStart({ provider: "openai" })).resolves.toEqual(payload);

    const [url, init] = lastFetchCall(fetchMock);
    expect(url).toBe("/api/ai/oauth/pkce/start");
    expect(init?.method).toBe("POST");
    expect(JSON.parse(String(init?.body))).toEqual({ provider: "openai" });
  });

  it("POST PKCE 兑换命中 /pkce/exchange 且完整携带一次性凭证", async () => {
    const payload = {
      status: "authorized",
      provider: "openai",
      expires_at: 4_102_444_800,
      scope: "openid profile",
    };
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse(payload));
    vi.stubGlobal("fetch", fetchMock);

    const body = {
      provider: "openai",
      code: "auth-code-xyz",
      code_verifier: "verifier-1",
      redirect_uri: "http://localhost:1455/auth/callback",
      state: "state-1",
    };
    await expect(api.oauthPkceExchange(body)).resolves.toEqual(payload);

    const [url, init] = lastFetchCall(fetchMock);
    expect(url).toBe("/api/ai/oauth/pkce/exchange");
    expect(init?.method).toBe("POST");
    expect(JSON.parse(String(init?.body))).toEqual(body);
  });

  it("GET 令牌状态命中 /api/ai/oauth/status", async () => {
    const payload = {
      auth_type: "oauth",
      provider: "github-copilot",
      has_token: true,
      token_hint: "gho_••••1234",
      expires_at: 4_102_444_800,
      scope: "read:user",
      configured: true,
      refresher_available: true,
    };
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse(payload));
    vi.stubGlobal("fetch", fetchMock);

    await expect(api.oauthStatus()).resolves.toEqual(payload);

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = lastFetchCall(fetchMock);
    expect(url).toBe("/api/ai/oauth/status");
    expect(init?.method).toBeUndefined();
  });
});
