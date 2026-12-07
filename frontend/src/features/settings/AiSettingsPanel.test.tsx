import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useLocaleStore } from "@/i18n";
import { api } from "@/lib/api";
import type { AIConfig } from "@/lib/types";
import { useSettingsStore } from "@/store/settings";
import { AiSettingsPanel } from "./AiSettingsPanel";

vi.mock("@/lib/api", () => ({
  api: {
    aiConfig: vi.fn(),
    updateAIConfig: vi.fn(),
    testAIConfig: vi.fn(),
    modelEntries: vi.fn(),
    fetchModels: vi.fn(),
    updatePickerVisibility: vi.fn(),
    startIndex: vi.fn(),
    oauthProviders: vi.fn(),
    oauthStatus: vi.fn(),
    oauthDeviceStart: vi.fn(),
    oauthDevicePoll: vi.fn(),
    oauthPkceStart: vi.fn(),
    oauthPkceExchange: vi.fn(),
  },
}));

const mockedAiConfig = vi.mocked(api.aiConfig);
const mockedUpdateAiConfig = vi.mocked(api.updateAIConfig);
const mockedTestAiConfig = vi.mocked(api.testAIConfig);
const mockedModelEntries = vi.mocked(api.modelEntries);
const mockedFetchModels = vi.mocked(api.fetchModels);
const mockedUpdatePickerVisibility = vi.mocked(api.updatePickerVisibility);
const mockedOAuthProviders = vi.mocked(api.oauthProviders);
const mockedOAuthStatus = vi.mocked(api.oauthStatus);

function makeConfig(overrides: Partial<AIConfig["llm"]> = {}): AIConfig {
  return {
    llm: {
      provider: "openai",
      base_url: "https://api.openai.com/v1",
      model: "gpt-4o",
      api_key_set: true,
      api_key_hint: "sk-••••1234",
      temperature: 0.1,
      max_tokens: 4096,
      configured: true,
      protocol: "openai",
      auth_type: "api_key",
      role_models: {},
      ...overrides,
    },
    embedding: {
      provider: "hash",
      base_url: "",
      model: "hash-1024",
      api_key_set: false,
      api_key_hint: null,
      dim: 1024,
      configured: true,
    },
    catalog: {
      llm: [
        {
          id: "openai",
          label: "OpenAI",
          description: "OpenAI official API",
          base_url: "https://api.openai.com/v1",
          docs_url: "",
          requires_key: true,
          models: [{ id: "gpt-4o", label: "GPT-4o" }],
          default_model: "gpt-4o",
          supports_dimensions: false,
          custom: false,
          env_keys: ["OPENAI_API_KEY"],
        },
        {
          id: "ollama",
          label: "Ollama 本地",
          description: "Local endpoint",
          base_url: "http://127.0.0.1:11434/v1",
          docs_url: "",
          requires_key: false,
          models: [{ id: "qwen2.5-coder:7b", label: "Qwen 2.5 Coder" }],
          default_model: "qwen2.5-coder:7b",
          supports_dimensions: false,
          custom: false,
          env_keys: [],
        },
        {
          id: "custom",
          label: "自定义兼容接口",
          description: "Custom OpenAI compatible endpoint",
          base_url: "",
          docs_url: "",
          requires_key: true,
          models: [],
          default_model: "",
          supports_dimensions: false,
          custom: true,
          env_keys: [],
        },
      ],
      embedding: [
        {
          id: "hash",
          label: "Hash",
          description: "Dev hash",
          base_url: "",
          docs_url: "",
          requires_key: false,
          models: [{ id: "hash-1024", label: "hash-1024" }],
          default_model: "hash-1024",
          supports_dimensions: true,
          custom: false,
        },
      ],
    },
  };
}

function renderPanel() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  return render(
    <QueryClientProvider client={client}>
      <AiSettingsPanel workspaceId="ws-1" />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  useLocaleStore.setState({ locale: "zh" });
  useSettingsStore.setState({ open: true, section: "ai" });
  mockedModelEntries.mockResolvedValue([]);
  mockedOAuthProviders.mockResolvedValue([]);
  mockedOAuthStatus.mockResolvedValue({
    auth_type: "api_key",
    provider: "",
    has_token: false,
    token_hint: null,
    expires_at: null,
    scope: "",
    configured: false,
    refresher_available: false,
  });
});

describe("AiSettingsPanel · 鉴权方式、线协议与按角色模型路由", () => {
  it("加载时回显 auth_type、protocol 与 role_models", async () => {
    mockedAiConfig.mockResolvedValue(
      makeConfig({
        auth_type: "oauth",
        protocol: "responses",
        role_models: {
          subagent: "gpt-4o-mini",
          compaction: "gpt-4.1-nano",
        },
      }),
    );

    renderPanel();

    expect(await screen.findByTestId("auth-type-oauth")).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByTestId("auth-type-api_key")).toHaveAttribute("aria-pressed", "false");
    expect(screen.getByLabelText("OAuth Bearer 令牌")).toBeInTheDocument();

    // 有已保存的角色模型覆写时自动展开，正确回显对应输入框
    expect(screen.getByTestId("role-model-subagent")).toHaveValue("gpt-4o-mini");
    expect(screen.getByTestId("role-model-compaction")).toHaveValue("gpt-4.1-nano");
    expect(screen.getByTestId("role-model-memory_extract")).toHaveValue("");

    // 展开自定义设置回显线协议
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "自定义设置" }));
    expect(screen.getByTestId("llm-protocol-select")).toHaveValue("responses");
  });

  it("切换为无鉴权（none）时隐藏密钥输入框并在测试/保存时传 auth_type=none", async () => {
    const user = userEvent.setup();
    const initial = makeConfig({ api_key_set: false, api_key_hint: null });
    mockedAiConfig.mockResolvedValue(initial);
    mockedTestAiConfig.mockResolvedValue({
      ok: true,
      target: "llm",
      latency_ms: 12,
      model: "gpt-4o",
      detail: "ok",
    });
    mockedUpdateAiConfig.mockResolvedValue(makeConfig({ auth_type: "none" }));

    renderPanel();

    const apiKeyBtn = await screen.findByTestId("auth-type-api_key");
    expect(apiKeyBtn).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByLabelText("API Key")).toBeInTheDocument();

    await user.click(screen.getByTestId("auth-type-none"));

    expect(screen.queryByLabelText("API Key")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("OAuth Bearer 令牌")).not.toBeInTheDocument();
    expect(screen.getByTestId("auth-type-none")).toHaveAttribute("aria-pressed", "true");

    await user.click(screen.getByRole("button", { name: "测试连接" }));
    await waitFor(() => {
      expect(mockedTestAiConfig).toHaveBeenCalledWith(
        expect.objectContaining({
          target: "llm",
          llm: expect.objectContaining({
            auth_type: "none",
            api_key: undefined,
            protocol: "openai",
            role_models: {},
          }),
        }),
      );
    });

    await user.click(screen.getByRole("button", { name: "保存" }));
    await waitFor(() => {
      expect(mockedUpdateAiConfig).toHaveBeenCalledWith(
        expect.objectContaining({
          llm: expect.objectContaining({
            auth_type: "none",
            api_key: undefined,
          }),
        }),
      );
    });
  });

  it("切换为 oauth、配置预设模式 protocol 与 role_models 后保存精确载荷，并支持全空清空", async () => {
    const user = userEvent.setup();
    const initial = makeConfig({ api_key_set: false, api_key_hint: null });
    mockedAiConfig.mockResolvedValue(initial);
    mockedUpdateAiConfig.mockImplementation(async (body) =>
      makeConfig({
        auth_type: body.llm?.auth_type ?? "api_key",
        protocol: body.llm?.protocol ?? "openai",
        role_models: body.llm?.role_models ?? {},
      }),
    );

    renderPanel();

    await user.click(await screen.findByTestId("auth-type-oauth"));
    const tokenInput = screen.getByLabelText("OAuth Bearer 令牌");
    expect(tokenInput).toHaveAttribute(
      "placeholder",
      "粘贴 OAuth Bearer 令牌（留空保留已保存令牌）",
    );
    await user.type(tokenInput, "oauth-secret-token");

    // 预设模式展开自定义设置切换线协议为 anthropic
    await user.click(screen.getByRole("button", { name: "自定义设置" }));
    await user.selectOptions(screen.getByTestId("llm-protocol-select"), "anthropic");

    // 展开按角色模型路由填写三个角色
    await user.click(screen.getByRole("button", { name: "按角色模型路由（可选）" }));
    await user.type(screen.getByTestId("role-model-subagent"), " claude-haiku-4-5 ");
    await user.type(screen.getByTestId("role-model-compaction"), "gpt-4o-mini");
    await user.type(screen.getByTestId("role-model-memory_extract"), "deepseek-chat");

    await user.click(screen.getByRole("button", { name: "保存" }));

    await waitFor(() => {
      expect(mockedUpdateAiConfig).toHaveBeenCalledWith(
        expect.objectContaining({
          llm: {
            provider: "openai",
            base_url: "https://api.openai.com/v1",
            model: "gpt-4o",
            api_key: "oauth-secret-token",
            temperature: 0.1,
            max_tokens: 4096,
            protocol: "anthropic",
            auth_type: "oauth",
            role_models: {
              subagent: "claude-haiku-4-5",
              compaction: "gpt-4o-mini",
              memory_extract: "deepseek-chat",
            },
          },
        }),
      );
    });

    // 清空所有角色模型后再次保存：提交空对象 {} 以清空数据库覆盖
    await user.clear(screen.getByTestId("role-model-subagent"));
    await user.clear(screen.getByTestId("role-model-compaction"));
    await user.clear(screen.getByTestId("role-model-memory_extract"));
    await user.click(screen.getByRole("button", { name: "保存" }));

    await waitFor(() => {
      expect(mockedUpdateAiConfig).toHaveBeenLastCalledWith(
        expect.objectContaining({
          llm: expect.objectContaining({
            role_models: {},
          }),
        }),
      );
    });
  }, 15_000);

  it("支持切换到网页抓取 (web_fetch) 标签页配置自定义 API 地址与密钥并测试/保存", async () => {
    const user = userEvent.setup();
    const initial = {
      ...makeConfig(),
      web_fetch: {
        url: "https://api.deepseek.com/v1/tools/fetch",
        api_key_set: true,
        api_key_hint: "••••c117",
        configured: true,
      },
    };
    mockedAiConfig.mockResolvedValue(initial);
    mockedTestAiConfig.mockResolvedValue({
      ok: true,
      target: "web_fetch",
      latency_ms: 42,
      model: "web_fetch",
      detail: "网页搜索与抓取 · 5929 chars",
    });
    mockedUpdateAiConfig.mockResolvedValue(initial);

    renderPanel();

    const tabBtn = await screen.findByRole("button", { name: "网页抓取 (web_fetch)" });
    await user.click(tabBtn);

    const urlInput = screen.getByTestId("web-fetch-url-input");
    const keyInput = screen.getByTestId("web-fetch-key-input");
    expect(urlInput).toHaveValue("https://api.deepseek.com/v1/tools/fetch");
    expect(keyInput).toHaveAttribute("placeholder", "已保存 ••••c117，留空保持不变");

    await user.clear(urlInput);
    await user.type(urlInput, "https://api.deepseek.com/v1/tools/fetch");
    await user.type(keyInput, "sk-custom-fetch-key");

    await user.click(screen.getByTestId("web-fetch-test-btn"));
    await waitFor(() => {
      expect(mockedTestAiConfig).toHaveBeenCalledWith({
        target: "web_fetch",
        web_fetch: {
          url: "https://api.deepseek.com/v1/tools/fetch",
          api_key: "sk-custom-fetch-key",
        },
      });
    });
    expect(await screen.findByText(/网页搜索与抓取 · 5929 chars/)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "保存" }));
    await waitFor(() => {
      expect(mockedUpdateAiConfig).toHaveBeenCalledWith(
        expect.objectContaining({
          web_fetch: {
            url: "https://api.deepseek.com/v1/tools/fetch",
            api_key: "sk-custom-fetch-key",
          },
        }),
      );
    });
  });

  it("支持多套餐展示、一键切换套餐、新增套餐与添加套餐内模型", async () => {
    const user = userEvent.setup();
    const initial: AIConfig = {
      ...makeConfig({
        profile_id: "plan-spark",
        profile_name: "讯飞星火免费套餐",
        provider: "openai",
        model: "gpt-4o",
        models: ["gpt-4o", "gpt-4o-mini"],
      }),
      llm_profiles: [
        {
          id: "plan-spark",
          name: "讯飞星火免费套餐",
          provider: "openai",
          base_url: "https://api.openai.com/v1",
          model: "gpt-4o",
          models: ["gpt-4o", "gpt-4o-mini"],
          api_key_set: true,
          api_key_hint: "••••1234",
          protocol: "openai",
          auth_type: "api_key",
          temperature: 0.1,
          max_tokens: 4096,
          configured: true,
          active: true,
        },
        {
          id: "plan-ollama",
          name: "本地 Ollama 套餐",
          provider: "ollama",
          base_url: "http://127.0.0.1:11434/v1",
          model: "qwen2.5-coder:7b",
          models: ["qwen2.5-coder:7b"],
          api_key_set: false,
          api_key_hint: null,
          protocol: "openai",
          auth_type: "none",
          temperature: 0.1,
          max_tokens: 4096,
          configured: true,
          active: false,
        },
      ],
    };
    mockedAiConfig.mockResolvedValue(initial);
    mockedUpdateAiConfig.mockResolvedValue(initial);

    renderPanel();

    expect(await screen.findByTestId("llm-plan-row-plan-spark")).toBeInTheDocument();
    expect(screen.getByTestId("llm-plan-row-plan-ollama")).toBeInTheDocument();

    // 点击第二个套餐的「切换使用」按钮
    await user.click(screen.getByTestId("use-plan-plan-ollama"));
    await waitFor(() => {
      expect(mockedUpdateAiConfig).toHaveBeenCalledWith({
        llm: {
          profile_id: "plan-ollama",
          provider: "ollama",
          model: "qwen2.5-coder:7b",
        },
      });
    });

    // 点击「新增套餐」按钮并添加自定义模型 ID
    await user.click(screen.getByTestId("add-llm-plan-btn"));
    const planNameInput = screen.getByTestId("llm-plan-name-input");
    await user.clear(planNameInput);
    await user.type(planNameInput, "我的新套餐");

    const addModelInput = screen.getByTestId("llm-plan-add-model-input");
    await user.type(addModelInput, "o3-mini");
    await user.click(screen.getByTestId("llm-plan-add-model-btn"));

    await user.click(screen.getByRole("button", { name: "保存" }));
    await waitFor(() => {
      expect(mockedUpdateAiConfig).toHaveBeenLastCalledWith(
        expect.objectContaining({
          llm: expect.objectContaining({
            profile_name: "我的新套餐",
            models: expect.arrayContaining(["o3-mini"]),
          }),
        }),
      );
    });
  });

  it("双栏工作台展示视觉化 Provider 卡片，选择思考强度 high 后保存透传 thinking_level，切换非推理供应商自动重置为 off", async () => {
    const user = userEvent.setup();
    const initial = makeConfig({ model: "o3-mini" });
    mockedAiConfig.mockResolvedValue(initial);
    mockedUpdateAiConfig.mockResolvedValue(makeConfig({ model: "o3-mini", thinking_level: "high" }));

    renderPanel();

    expect(await screen.findByTestId("llm-workbench-sidebar")).toBeInTheDocument();
    expect(screen.getByTestId("llm-provider-grid")).toBeInTheDocument();

    await user.click(screen.getByTestId("thinking-level-high"));
    expect(screen.getByTestId("thinking-level-high")).toHaveAttribute("aria-pressed", "true");

    await user.click(screen.getByRole("button", { name: "保存" }));
    await waitFor(() => {
      expect(mockedUpdateAiConfig).toHaveBeenLastCalledWith(
        expect.objectContaining({
          llm: expect.objectContaining({
            provider: "openai",
            thinking_level: "high",
          }),
        }),
      );
    });

    await user.click(screen.getByTestId("provider-card-ollama"));
    expect(screen.getByTestId("provider-card-ollama")).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByLabelText("供应商")).toHaveValue("ollama");
    expect(screen.getByTestId("thinking-level-off")).toHaveAttribute("aria-pressed", "true");

    await user.click(screen.getByRole("button", { name: "保存" }));
    await waitFor(() => {
      expect(mockedUpdateAiConfig).toHaveBeenLastCalledWith(
        expect.objectContaining({
          llm: expect.objectContaining({
            provider: "ollama",
            thinking_level: "off",
          }),
        }),
      );
    });
  });

  it("支持在套餐区直接实时拉取远端模型加入套餐，并按分类与搜索筛选供应商", async () => {
    const user = userEvent.setup();
    const initial: AIConfig = {
      ...makeConfig({ profile_id: "plan-openai", profile_name: "OpenAI" }),
      llm_profiles: [
        {
          id: "plan-openai",
          name: "OpenAI",
          provider: "openai",
          base_url: "https://api.openai.com/v1",
          model: "gpt-4o",
          models: ["gpt-4o"],
          api_key_set: true,
          api_key_hint: "sk-••••1234",
          protocol: "openai",
          auth_type: "api_key",
          temperature: 0.1,
          max_tokens: 4096,
          configured: true,
          active: true,
        },
      ],
    };
    initial.catalog.llm.push({
      id: "openrouter",
      label: "OpenRouter",
      description: "Gateway",
      base_url: "https://openrouter.ai/api/v1",
      docs_url: "",
      requires_key: true,
      models: [{ id: "anthropic/claude-sonnet-4", label: "claude-sonnet-4" }],
      default_model: "anthropic/claude-sonnet-4",
      supports_dimensions: false,
      custom: false,
      protocol: "openai",
      category: "gateway",
    });
    mockedAiConfig.mockResolvedValue(initial);
    mockedUpdateAiConfig.mockResolvedValue(initial);
    mockedFetchModels.mockResolvedValue({
      provider_id: "openai",
      base_url: "https://api.openai.com/v1",
      models: [
        {
          model_id: "gpt-5.4-live",
          known: false,
          suggested_modality: "chat",
          suggested_context_tokens: 256000,
          suggested_max_output_tokens: 32768,
        },
      ],
      error: "",
    });

    renderPanel();

    await user.click(await screen.findByTestId("llm-plan-fetch-models-btn"));
    await waitFor(() => {
      expect(mockedFetchModels).toHaveBeenCalledWith(
        expect.objectContaining({ provider_id: "openai" }),
      );
    });
    const liveBox = await screen.findByTestId("llm-plan-live-models");
    expect(liveBox).toHaveTextContent("gpt-5.4-live");
    await user.click(screen.getByRole("button", { name: /\+\s*gpt-5\.4-live/ }));

    await user.click(screen.getByTestId("provider-cat-gateway"));
    expect(screen.queryByTestId("provider-card-openai")).toBeNull();
    expect(screen.getByTestId("provider-card-openrouter")).toBeInTheDocument();

    await user.type(screen.getByTestId("llm-provider-search"), "router");
    expect(screen.getByTestId("provider-card-openrouter")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "保存" }));
    await waitFor(() => {
      expect(mockedUpdateAiConfig).toHaveBeenLastCalledWith(
        expect.objectContaining({
          llm: expect.objectContaining({
            models: expect.arrayContaining(["gpt-5.4-live"]),
          }),
        }),
      );
    });
  });

  it("支持在设置侧边栏切换模型在聊天框选择器中的显隐，且移除本地预设分类", async () => {
    const user = userEvent.setup();
    const initial: AIConfig = {
      ...makeConfig({ provider: "custom", model: "workbuddy/hy4flash-free" }),
      hidden_picker_models: [],
      llm_profiles: [
        {
          id: "local-gateway",
          name: "本地网关 (3425)",
          provider: "custom",
          base_url: "http://127.0.0.1:3425/v1",
          model: "workbuddy/hy4flash-free",
          models: ["workbuddy/hy4flash-free", "workbuddy/deepseek-v4.1-flash"],
          api_key_set: true,
          api_key_hint: "ma••ie",
          protocol: "openai",
          auth_type: "api_key",
          temperature: 0.1,
          max_tokens: 4096,
          configured: true,
          active: true,
        },
      ],
    };
    mockedAiConfig.mockResolvedValue(initial);
    mockedUpdatePickerVisibility.mockResolvedValue({
      active_profile_id: "local-gateway",
      active_provider: "custom",
      active_model: "workbuddy/hy4flash-free",
      active_thinking_level: "off",
      hidden_picker_models: ["local-gateway::workbuddy/deepseek-v4.1-flash"],
      groups: [],
    });

    renderPanel();

    expect(
      await screen.findByTestId("toggle-model-visible-local-gateway-workbuddy/deepseek-v4.1-flash"),
    ).toBeInTheDocument();
    expect(screen.queryByTestId("provider-cat-local")).toBeNull();

    await user.click(
      screen.getByTestId("toggle-model-visible-local-gateway-workbuddy/deepseek-v4.1-flash"),
    );
    await waitFor(() => {
      expect(mockedUpdatePickerVisibility).toHaveBeenCalledWith({
        profile_id: "local-gateway",
        model_id: "workbuddy/deepseek-v4.1-flash",
        visible: false,
      });
    });
  });

  it("支持在高级抽屉中配置自定义思考预算并保存透传 thinking_budgets", async () => {
    const user = userEvent.setup();
    const initial = makeConfig({
      provider: "anthropic",
      model: "claude-sonnet-4",
      protocol: "anthropic",
      thinking_level: "high",
      thinking_budgets: { high: 16384 },
    });
    mockedAiConfig.mockResolvedValue(initial);
    mockedUpdateAiConfig.mockResolvedValue(initial);

    renderPanel();

    await user.click(await screen.findByRole("button", { name: "自定义设置" }));
    const highBudgetInput = await screen.findByTestId("thinking-budget-high");
    expect(highBudgetInput).toHaveValue(16384);

    await user.clear(highBudgetInput);
    await user.type(highBudgetInput, "24576");
    await user.click(screen.getByRole("button", { name: "保存" }));

    await waitFor(() => {
      expect(mockedUpdateAiConfig).toHaveBeenLastCalledWith(
        expect.objectContaining({
          llm: expect.objectContaining({
            thinking_budgets: expect.objectContaining({ high: 24576 }),
          }),
        }),
      );
    });
  });

  it("R1 回归：自定义模式输入 openai-proxy 途中经 openai 不卸载，首次保存透传 profile_name", async () => {
    const user = userEvent.setup();
    const initial: AIConfig = {
      ...makeConfig(),
      llm_profiles: [],
    };
    mockedAiConfig.mockResolvedValue(initial);
    mockedUpdateAiConfig.mockResolvedValue(initial);

    renderPanel();

    await user.click(await screen.findByRole("button", { name: "自定义模型 API" }));
    const providerIdInput = screen.getByPlaceholderText("acme-gateway");
    const displayNameInput = screen.getByPlaceholderText("显示名称");

    await user.clear(providerIdInput);
    await user.type(providerIdInput, "openai");
    expect(screen.getByPlaceholderText("acme-gateway")).toBeInTheDocument();
    await user.type(providerIdInput, "-proxy");

    await user.clear(displayNameInput);
    await user.type(displayNameInput, "自建代理");

    await user.click(screen.getByRole("button", { name: "保存" }));
    await waitFor(() => {
      expect(mockedUpdateAiConfig).toHaveBeenLastCalledWith(
        expect.objectContaining({
          llm: expect.objectContaining({
            provider: "openai-proxy",
            profile_name: "自建代理",
          }),
        }),
      );
    });
  });

  it("协议选择器包含 Gemini / Vertex / Bedrock / Azure 原生协议", async () => {
    const user = userEvent.setup();
    mockedAiConfig.mockResolvedValue({ ...makeConfig(), llm_profiles: [] });
    renderPanel();
    await user.click(await screen.findByRole("button", { name: "自定义模型 API" }));
    const select = (await screen.findByTestId("llm-protocol-select")) as HTMLSelectElement;
    const values = Array.from(select.options).map((opt) => opt.value);
    expect(values).toEqual(
      expect.arrayContaining(["openai", "responses", "anthropic", "gemini", "vertex", "bedrock", "azure"]),
    );
  });
});
