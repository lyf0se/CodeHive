import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Brain, Check, ChevronDown, ExternalLink, Eye, EyeOff, Plus, RefreshCw, Search, Sparkles, X } from "lucide-react";
import { toast } from "sonner";

import { Button } from "@/components/ui/Button";
import { Input, Label } from "@/components/ui/Field";
import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import type {
  AIConfig,
  AIProvider,
  AITestResult,
  LLMAuthType,
  LLMProfileView,
  ModelFetchItem,
  RegisteredProviderGroupView,
  ThinkingLevel,
} from "@/lib/types";
import { cn } from "@/lib/utils";
import { useSettingsStore } from "@/store/settings";
import { ModelDirectorySection } from "./ModelDirectorySection";

type Kind = "llm" | "embedding";
type RoleTab = Kind | "web_fetch";

const DEFAULT_WEB_FETCH_URL = "https://api.deepseek.com/v1/tools/fetch";
const REASONING_MODEL_RE =
  /(reasoner|deepseek-r1|\bo1\b|\bo3\b|\bo4\b|qwq|qwen3|claude-(?:3-7|3\.7|4|sonnet-4|opus-4|haiku-4)|gemini-2\.5|thinking|spark-x|kimi-k2|glm-(?:4\.7|5)|mimo-v2|ring-2)/i;

function isReasoningModelId(modelId: string): boolean {
  return REASONING_MODEL_RE.test(modelId.trim());
}

function normalizeThinkingLevel(value?: string | null): ThinkingLevel {
  if (value === "low" || value === "medium" || value === "high") return value;
  return "off";
}

function thinkingLabelKey(level: ThinkingLevel): string {
  switch (level) {
    case "low":
      return "ai.thinkingLow";
    case "medium":
      return "ai.thinkingMedium";
    case "high":
      return "ai.thinkingHigh";
    default:
      return "ai.thinkingOff";
  }
}

interface WebFetchDraft {
  url: string;
  apiKey: string;
}

interface RoleModelsDraft {
  subagent: string;
  compaction: string;
  memory_extract: string;
}

interface Draft {
  /** 套餐唯一标识（仅 LLM 角色使用） */
  profileId?: string;
  /** 套餐自定义名称（仅 LLM 角色使用） */
  profileName?: string;
  /** 是否正在新建一套尚未保存的套餐 */
  isNewProfile?: boolean;
  /** 该套餐已保存密钥状态（供切换编辑不同套餐时准确展示提示） */
  savedKeySet?: boolean;
  savedKeyHint?: string | null;
  provider: string;
  baseUrl: string;
  model: string;
  /** 该套餐下已启用的可切换模型 ID 列表（仅 LLM 角色使用） */
  models: string[];
  apiKey: string;
  temperature: string;
  maxTokens: string;
  /** wire 协议：openai | responses | anthropic（仅 LLM 角色使用）。 */
  protocol: string;
  /** 鉴权方式：api_key | oauth | none（仅 LLM 角色使用）。 */
  authType: LLMAuthType;
  /** 默认思考强度（仅 LLM 角色使用）。 */
  thinkingLevel: ThinkingLevel;
  /** 是否在本次编辑中主动修改过思考强度。 */
  thinkingLevelDirty?: boolean;
  /** 按角色覆写的模型路由（仅 LLM 角色使用）。 */
  roleModels: RoleModelsDraft;
}

const ROLE_MODEL_FIELDS: Array<{
  key: keyof RoleModelsDraft;
  labelKey: string;
}> = [
  { key: "subagent", labelKey: "ai.roleSubagent" },
  { key: "compaction", labelKey: "ai.roleCompaction" },
  { key: "memory_extract", labelKey: "ai.roleMemoryExtract" },
];

function normalizeAuthType(value?: string | null): LLMAuthType {
  if (value === "oauth" || value === "none") return value;
  return "api_key";
}

function roleModelsFrom(raw?: Record<string, string>): RoleModelsDraft {
  return {
    subagent: raw?.subagent ?? "",
    compaction: raw?.compaction ?? "",
    memory_extract: raw?.memory_extract ?? "",
  };
}

function toRoleModelsPayload(roleModels: RoleModelsDraft): Record<string, string> {
  const payload: Record<string, string> = {};
  for (const [role, model] of Object.entries(roleModels)) {
    const trimmed = model.trim();
    if (trimmed) payload[role] = trimmed;
  }
  return payload;
}

function hasAnyRoleModel(roleModels: RoleModelsDraft): boolean {
  return Object.values(roleModels).some((value) => value.trim().length > 0);
}

function dedupeModels(primary: string, list?: string[]): string[] {
  const out: string[] = [];
  const p = primary.trim();
  if (p) out.push(p);
  for (const item of list ?? []) {
    const m = item.trim();
    if (m && !out.includes(m)) out.push(m);
  }
  return out;
}

function draftFromProfile(config: AIConfig, profile: LLMProfileView): Draft {
  return {
    profileId: profile.id,
    profileName: profile.name,
    isNewProfile: false,
    savedKeySet: profile.api_key_set,
    savedKeyHint: profile.api_key_hint,
    provider: profile.provider,
    baseUrl: profile.base_url,
    model: profile.model,
    models: dedupeModels(profile.model, profile.models),
    apiKey: "",
    temperature: String(profile.temperature ?? config.llm.temperature ?? 0.1),
    maxTokens: String(profile.max_tokens ?? config.llm.max_tokens ?? 4096),
    protocol: profile.protocol || "openai",
    authType: normalizeAuthType(profile.auth_type),
    thinkingLevel: normalizeThinkingLevel(profile.thinking_level ?? config.llm.thinking_level),
    thinkingLevelDirty: false,
    roleModels: roleModelsFrom(config.llm.role_models),
  };
}

function draftFrom(config: AIConfig, kind: Kind): Draft {
  const current = config[kind];
  if (kind === "llm") {
    const activeProf =
      config.llm_profiles?.find((p) => p.active) ??
      config.llm_profiles?.find((p) => p.id === config.llm.profile_id);
    if (activeProf) {
      return draftFromProfile(config, activeProf);
    }
    const preset = config.catalog.llm.find((item) => item.id === config.llm.provider);
    return {
      profileId: config.llm.profile_id || config.llm.provider,
      profileName: config.llm.profile_name || preset?.label || config.llm.provider,
      isNewProfile: false,
      savedKeySet: config.llm.api_key_set,
      savedKeyHint: config.llm.api_key_hint,
      provider: config.llm.provider,
      baseUrl: config.llm.base_url,
      model: config.llm.model,
      models: dedupeModels(
        config.llm.model,
        config.llm.models ?? preset?.models.map((m) => m.id),
      ),
      apiKey: "",
      temperature: String(config.llm.temperature),
      maxTokens: String(config.llm.max_tokens),
      protocol: config.llm.protocol ?? "openai",
      authType: normalizeAuthType(config.llm.auth_type),
      thinkingLevel: normalizeThinkingLevel(config.llm.thinking_level),
      thinkingLevelDirty: false,
      roleModels: roleModelsFrom(config.llm.role_models),
    };
  }
  return {
    provider: current.provider,
    baseUrl: current.base_url,
    model: current.model,
    models: [],
    apiKey: "",
    temperature: "",
    maxTokens: "",
    protocol: "openai",
    authType: "api_key",
    thinkingLevel: "off",
    thinkingLevelDirty: false,
    roleModels: roleModelsFrom(),
  };
}

function providerOf(config: AIConfig, kind: Kind, id: string): AIProvider | undefined {
  return config.catalog[kind].find((item) => item.id === id);
}

/** Dictionary copy wins; the backend catalog is the fallback. */
function localize(t: (key: string) => string, key: string, fallback: string): string {
  const value = t(key);
  return value === key ? fallback : value;
}

export function AiSettingsPanel({ workspaceId }: { workspaceId?: string }) {
  const closeSettings = useSettingsStore((state) => state.closeSettings);
  const { t } = useI18n();
  const queryClient = useQueryClient();
  const [llm, setLlm] = useState<Draft | null>(null);
  const [embedding, setEmbedding] = useState<Draft | null>(null);
  const [webFetch, setWebFetch] = useState<WebFetchDraft>({
    url: DEFAULT_WEB_FETCH_URL,
    apiKey: "",
  });
  const [embeddingDirty, setEmbeddingDirty] = useState(false);
  const [results, setResults] = useState<Partial<Record<RoleTab, AITestResult>>>({});
  const [role, setRole] = useState<RoleTab>("llm");

  const config = useQuery({ queryKey: ["ai-config"], queryFn: api.aiConfig });
  const registryQuery = useQuery({
    queryKey: ["ai-registry"],
    queryFn: async () => {
      if (typeof api.aiRegistry !== "function") return null;
      try {
        return (await api.aiRegistry()) ?? null;
      } catch {
        return null;
      }
    },
    retry: false,
  });

  useEffect(() => {
    if (!config.data) return;
    setLlm((value) => value ?? draftFrom(config.data, "llm"));
    setEmbedding((value) => value ?? draftFrom(config.data, "embedding"));
    setWebFetch((prev) => ({
      url: config.data.web_fetch?.url || prev.url || DEFAULT_WEB_FETCH_URL,
      apiKey: "",
    }));
  }, [config.data]);

  const save = useMutation({
    mutationFn: () => {
      if (!llm || !embedding) throw new Error("not ready");
      const llmPayload: Record<string, unknown> = {
        provider: llm.provider,
        base_url: llm.baseUrl,
        model: llm.model,
        api_key: llm.authType === "none" ? undefined : llm.apiKey ? llm.apiKey : undefined,
        temperature: Number(llm.temperature) || 0,
        max_tokens: Number(llm.maxTokens) || 2048,
        protocol: llm.protocol,
        auth_type: llm.authType,
        role_models: toRoleModelsPayload(llm.roleModels),
      };
      if (llm.profileId && (llm.isNewProfile || (config.data?.llm_profiles?.length ?? 0) > 0)) {
        llmPayload.profile_id = llm.profileId;
      }
      if (llm.profileName && (llm.isNewProfile || (config.data?.llm_profiles?.length ?? 0) > 0)) {
        llmPayload.profile_name = llm.profileName.trim();
      }
      if (llm.models && llm.models.length > 0 && (llm.isNewProfile || (config.data?.llm_profiles?.length ?? 0) > 0)) {
        llmPayload.models = dedupeModels(llm.model, llm.models);
      }
      if (llm.thinkingLevelDirty || (llm.thinkingLevel && llm.thinkingLevel !== "off")) {
        llmPayload.thinking_level = llm.thinkingLevel;
      }
      return api.updateAIConfig({
        llm: llmPayload as unknown as AIConfig["llm"],
        embedding: {
          provider: embedding.provider,
          base_url: embedding.baseUrl,
          model: embedding.model,
          api_key: embedding.apiKey ? embedding.apiKey : undefined,
        },
        web_fetch: {
          url: webFetch.url.trim() || DEFAULT_WEB_FETCH_URL,
          api_key: webFetch.apiKey ? webFetch.apiKey : undefined,
        },
      });
    },
    onSuccess: (data) => {
      setLlm(draftFrom(data, "llm"));
      setEmbedding(draftFrom(data, "embedding"));
      setWebFetch({
        url: data.web_fetch?.url || DEFAULT_WEB_FETCH_URL,
        apiKey: "",
      });
      queryClient.setQueryData(["ai-config"], data);
      queryClient.invalidateQueries({ queryKey: ["ai-registry"] });
      queryClient.invalidateQueries({ queryKey: ["health"] });
      toast.success(t("ai.saved"));
    },
    onError: (error: Error) => toast.error(t("ai.saveFailed"), { description: error.message }),
  });

  const switchPlan = useMutation({
    mutationFn: (profile: LLMProfileView) =>
      api.updateAIConfig({
        llm: {
          profile_id: profile.id,
          provider: profile.provider,
          model: profile.model,
        },
      }),
    onSuccess: (data, profile) => {
      setLlm(draftFrom(data, "llm"));
      queryClient.setQueryData(["ai-config"], data);
      queryClient.invalidateQueries({ queryKey: ["ai-registry"] });
      queryClient.invalidateQueries({ queryKey: ["health"] });
      toast.success(t("ai.planSwitched", { name: profile.name }));
    },
    onError: (error: Error) => toast.error(error.message),
  });

  const deletePlan = useMutation({
    mutationFn: (profileId: string) =>
      api.updateAIConfig({
        delete_profile_id: profileId,
      }),
    onSuccess: (data) => {
      setLlm(draftFrom(data, "llm"));
      queryClient.setQueryData(["ai-config"], data);
      queryClient.invalidateQueries({ queryKey: ["ai-registry"] });
      queryClient.invalidateQueries({ queryKey: ["health"] });
      toast.success(t("ai.planDeleted"));
    },
    onError: (error: Error) => toast.error(error.message),
  });

  const togglePickerVisibility = useMutation({
    mutationFn: (body: { profile_id: string; model_id?: string | null; visible: boolean }) => {
      if (typeof api.updatePickerVisibility !== "function") {
        throw new Error("picker visibility API unavailable");
      }
      return api.updatePickerVisibility(body);
    },
    onSuccess: (data) => {
      queryClient.setQueryData(["ai-registry"], data);
      queryClient.invalidateQueries({ queryKey: ["ai-config"] });
    },
    onError: (error: Error) => toast.error(error.message),
  });

  const hiddenPickerSet = new Set(
    registryQuery.data?.hidden_picker_models ?? config.data?.hidden_picker_models ?? [],
  );

  const test = useMutation({
    mutationFn: (kind: RoleTab) => {
      if (kind === "web_fetch") {
        return api.testAIConfig({
          target: "web_fetch",
          web_fetch: {
            url: webFetch.url.trim() || DEFAULT_WEB_FETCH_URL,
            api_key: webFetch.apiKey ? webFetch.apiKey : undefined,
          },
        });
      }
      const draft = kind === "llm" ? llm : embedding;
      if (!draft) throw new Error("not ready");
      const apiKey =
        kind === "llm" && draft.authType === "none"
          ? undefined
          : draft.apiKey
            ? draft.apiKey
            : undefined;
      return api.testAIConfig({
        target: kind,
        [kind]: {
          provider: draft.provider,
          base_url: draft.baseUrl,
          model: draft.model,
          api_key: apiKey,
          ...(kind === "llm"
            ? {
                temperature: Number(draft.temperature) || 0,
                max_tokens: Number(draft.maxTokens) || 2048,
                protocol: draft.protocol,
                auth_type: draft.authType,
                role_models: toRoleModelsPayload(draft.roleModels),
              }
            : {}),
        },
      });
    },
    onSuccess: (result, kind) => setResults((prev) => ({ ...prev, [kind]: result })),
    onError: (error: Error, kind) =>
      setResults((prev) => ({
        ...prev,
        [kind]: { ok: false, target: kind, latency_ms: 0, model: "", detail: error.message },
      })),
  });

  const reindex = useMutation({
    mutationFn: () => api.startIndex(workspaceId!),
    onSuccess: () => {
      toast.success(t("ws.toastIndexStarted"));
      queryClient.invalidateQueries({ queryKey: ["index-jobs", workspaceId] });
    },
    onError: (error: Error) => toast.error(t("ws.toastIndexFailed"), { description: error.message }),
  });

  const catalog = config.data;

  if (config.isLoading || !catalog || !llm || !embedding) {
    return (
      <section className="panel p-5">
        <div className="mono-label">{t("ai.title")}</div>
        <div className="mt-3 h-24 animate-pulse rounded-lg bg-white/[0.03]" />
      </section>
    );
  }

  const applyProvider = (kind: Kind, providerId: string) => {
    const preset = providerOf(catalog, kind, providerId);
    const previous = kind === "llm" ? llm : embedding;
    const nextAuthType: LLMAuthType =
      kind === "llm"
        ? preset && !preset.requires_key
          ? "none"
          : previous.authType === "none" && preset?.requires_key
            ? "api_key"
            : previous.authType
        : "api_key";
    if (kind === "llm") {
      const existingProf = !previous.isNewProfile
        ? catalog.llm_profiles?.find(
            (p) => p.id === providerId || p.provider === providerId,
          )
        : undefined;
      if (existingProf && !previous.isNewProfile) {
        setLlm(draftFromProfile(catalog, existingProf));
        setResults((prev) => ({ ...prev, llm: undefined }));
        return;
      }
      const nextModel = preset?.default_model ?? "";
      const nextModels = dedupeModels(
        nextModel,
        preset?.models.map((m) => m.id),
      );
      const nextName = localize(t, `prov.${providerId}.label`, preset?.label ?? providerId);
      setLlm({
        ...previous,
        profileId: previous.isNewProfile ? previous.profileId : providerId,
        profileName: nextName,
        savedKeySet: false,
        savedKeyHint: null,
        provider: providerId,
        baseUrl: preset?.base_url ?? "",
        model: nextModel,
        models: nextModels,
        apiKey: previous.apiKey,
        protocol: preset?.protocol || "openai",
        authType: nextAuthType,
      });
      setResults((prev) => ({ ...prev, llm: undefined }));
      return;
    }
    const update: Draft = {
      provider: providerId,
      baseUrl: preset?.base_url ?? "",
      model: preset?.default_model ?? "",
      models: [],
      apiKey: previous?.apiKey ?? "",
      temperature: "",
      maxTokens: "",
      protocol: previous?.protocol ?? "openai",
      authType: nextAuthType,
      thinkingLevel: previous?.thinkingLevel ?? "off",
      thinkingLevelDirty: previous?.thinkingLevelDirty ?? false,
      roleModels: roleModelsFrom(),
    };
    setEmbedding(update);
    setEmbeddingDirty(true);
    setResults((prev) => ({ ...prev, [kind]: undefined }));
  };

  const handleStartAddPlan = () => {
    setRole("llm");
    const existingProviders = new Set((catalog.llm_profiles ?? []).map((p) => p.provider));
    const candidatePreset =
      catalog.catalog.llm.find((p) => !p.custom && !existingProviders.has(p.id)) ??
      catalog.catalog.llm[0];
    const providerId = candidatePreset?.id ?? "deepseek";
    const defaultModel = candidatePreset?.default_model ?? "";
    const presetLabel = localize(
      t,
      `prov.${providerId}.label`,
      candidatePreset?.label ?? providerId,
    );
    const newId = `plan-${providerId}-${Date.now().toString(36).slice(-4)}`;
    setLlm({
      profileId: newId,
      profileName: `${presetLabel}`,
      isNewProfile: true,
      savedKeySet: false,
      savedKeyHint: null,
      provider: providerId,
      baseUrl: candidatePreset?.base_url ?? "",
      model: defaultModel,
      models: dedupeModels(
        defaultModel,
        candidatePreset?.models.map((m) => m.id),
      ),
      apiKey: "",
      temperature: String(catalog.llm.temperature ?? 0.1),
      maxTokens: String(catalog.llm.max_tokens ?? 4096),
      protocol: candidatePreset?.protocol || "openai",
      authType: candidatePreset && !candidatePreset.requires_key ? "none" : "api_key",
      thinkingLevel: "off",
      thinkingLevelDirty: false,
      roleModels: llm.roleModels,
    });
    setResults((prev) => ({ ...prev, llm: undefined }));
  };

  const handleStartImportEnvGroup = (group: RegisteredProviderGroupView) => {
    setRole("llm");
    const firstModel = group.models[0]?.model_id ?? "";
    const modelIds = dedupeModels(
      firstModel,
      group.models.map((item) => item.model_id),
    );
    setLlm({
      profileId: `plan-${group.provider}-${Date.now().toString(36).slice(-4)}`,
      profileName: group.name,
      isNewProfile: true,
      savedKeySet: false,
      savedKeyHint: null,
      provider: group.provider,
      baseUrl: group.base_url,
      model: firstModel,
      models: modelIds,
      apiKey: "",
      temperature: String(catalog.llm.temperature ?? 0.1),
      maxTokens: String(catalog.llm.max_tokens ?? 4096),
      protocol: group.protocol || "openai",
      authType: normalizeAuthType(group.auth_type),
      thinkingLevel: normalizeThinkingLevel(group.thinking_level),
      thinkingLevelDirty: false,
      roleModels: llm.roleModels,
    });
    setResults((prev) => ({ ...prev, llm: undefined }));
  };

  // 取消 / 保存放在测试连接旁边（卡片内），切换角色时同一个按钮组生效。
  const formActions = (
    <>
      <Button variant="secondary" size="sm" className="text-[13px]" onClick={() => closeSettings()}>
        {t("common.cancel")}
      </Button>
      <Button
        variant="primary"
        size="sm"
        className="text-[13px]"
        onClick={() => save.mutate()}
        loading={save.isPending}
      >
        <Check className="h-3.5 w-3.5" />
        {t("ai.save")}
      </Button>
    </>
  );

  const llmPreset = providerOf(catalog, "llm", llm.provider);
  const embeddingPreset = providerOf(catalog, "embedding", embedding.provider);

  const roleRows: { kind: RoleTab; name: string; custom: boolean; ok: boolean }[] = [
    {
      kind: "llm",
      name: localize(t, `prov.${llm.provider}.label`, llmPreset?.label ?? llm.provider),
      custom: llmPreset?.custom ?? false,
      ok: Boolean(catalog.llm.configured),
    },
    {
      kind: "embedding",
      name: localize(
        t,
        `prov.${embedding.provider}.label`,
        embeddingPreset?.label ?? embedding.provider,
      ),
      custom: embeddingPreset?.custom ?? false,
      ok: Boolean(catalog.embedding.configured),
    },
    {
      kind: "web_fetch",
      name: `${t("ai.webFetch")} · DeepSeek Fetch API`,
      custom: (webFetch.url.trim() || DEFAULT_WEB_FETCH_URL) !== DEFAULT_WEB_FETCH_URL,
      ok: Boolean(catalog.web_fetch?.configured),
    },
  ];

  /** 删除自定义供应商：回落到该角色的第一个内置预设。 */
  const onDeleteCustom = (kind: RoleTab) => {
    if (kind === "web_fetch") {
      setWebFetch((prev) => ({ ...prev, url: DEFAULT_WEB_FETCH_URL }));
      return;
    }
    const preset = catalog.catalog[kind].find((provider) => !provider.custom);
    if (preset) applyProvider(kind, preset.id);
  };

  return (
    <section className="panel p-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex items-center gap-1.5 font-mono text-[12px] uppercase tracking-[0.12em] text-slate-500">
            <Sparkles className="h-3 w-3 text-accent" />
            {t("ai.title")}
          </div>
          <p className="mt-1 max-w-2xl text-[12px] leading-relaxed text-slate-500">{t("ai.hint")}</p>
        </div>
        <div className="flex items-center gap-2">
        </div>
      </div>

      {/* 已配置的供应商列表（DSH 模型页顶部样式：名称 · 自定义标签 · 状态点 · 编辑/删除） */}
      <div className="mt-3 space-y-2">
        {roleRows.map((row) => (
          <div
            key={row.kind}
            className="flex items-center gap-2 rounded-xl border border-line bg-white/[0.02] px-4 py-3"
          >
            <span className="text-[14px] text-slate-100">{row.name}</span>
            {row.custom ? (
              <span className="rounded border border-line px-1.5 py-0.5 text-[11px] text-slate-400">
                {t("ai.customTag")}
              </span>
            ) : null}
            <span
              className={cn("h-1.5 w-1.5 rounded-full", row.ok ? "bg-mint" : "bg-amber")}
              title={row.ok ? t("common.configured") : t("common.notConfigured")}
            />
            <div className="ml-auto flex items-center gap-2">
              <button
                type="button"
                onClick={() => setRole(row.kind)}
                className="rounded-lg border border-line bg-white/[0.04] px-2.5 py-1 text-[13px] text-slate-200 transition hover:border-line-strong hover:bg-white/[0.08]"
              >
                {t("common.edit")}
              </button>
              {row.custom ? (
                <button
                  type="button"
                  onClick={() => onDeleteCustom(row.kind)}
                  className="px-1 text-[13px] text-rose/80 transition hover:text-rose"
                >
                  {t("common.delete")}
                </button>
              ) : null}
            </div>
          </div>
        ))}
      </div>

      {/* 角色标签：一次只编辑一个角色（对齐 DSH 模型页的单编辑器结构） */}
      <div className="mt-4 inline-flex flex-wrap rounded-lg border border-line bg-white/[0.03] p-0.5">
        {([
          { kind: "llm" as const, label: t("ai.llm") },
          { kind: "embedding" as const, label: t("ai.embedding") },
          { kind: "web_fetch" as const, label: t("ai.webFetch") },
        ]).map((item) => (
          <button
            key={item.kind}
            type="button"
            onClick={() => setRole(item.kind)}
            aria-pressed={role === item.kind}
            className={cn(
              "rounded-md px-3 py-1.5 text-[13px] transition",
              role === item.kind
                ? "bg-white/[0.09] text-slate-100"
                : "text-slate-500 hover:text-slate-300",
            )}
          >
            {item.label}
          </button>
        ))}
      </div>

      <div className="mt-3">
        {role === "llm" ? (
          <div className="grid items-start gap-4 lg:grid-cols-[296px_minmax(0,1fr)]">
            {/* 左栏：多 Provider 套餐管理与环境变量发现侧边栏 */}
            <aside
              data-testid="llm-workbench-sidebar"
              className="rounded-xl border border-line bg-white/[0.02] p-3.5 space-y-3 lg:sticky lg:top-0"
            >
              <div className="flex items-start justify-between gap-2">
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="text-[13px] font-medium text-slate-100">
                      {t("ai.plansTitle")}
                    </span>
                    <span className="shrink-0 whitespace-nowrap rounded-full border border-line bg-white/[0.04] px-1.5 py-0.5 font-mono text-[10px] text-slate-400">
                      {t("ai.planCount", { count: catalog.llm_profiles?.length ?? 0 })}
                    </span>
                  </div>
                  <p className="mt-1 text-[11px] leading-relaxed text-slate-500">
                    {t("ai.plansHint")}
                  </p>
                </div>
                <Button
                  variant="secondary"
                  size="sm"
                  className="shrink-0 text-[12px]"
                  data-testid="add-llm-plan-btn"
                  onClick={handleStartAddPlan}
                >
                  <Plus className="h-3.5 w-3.5" />
                  {t("ai.addPlan")}
                </Button>
              </div>

              {(catalog.llm_profiles && catalog.llm_profiles.length > 0) ? (
                <div className="space-y-2">
                  {catalog.llm_profiles.map((prof) => {
                    const isEditing = !llm.isNewProfile && llm.profileId === prof.id;
                    const profModels =
                      prof.models && prof.models.length > 0 ? prof.models : [prof.model];
                    const profThinking = normalizeThinkingLevel(prof.thinking_level);
                    return (
                      <div
                        key={prof.id}
                        data-testid={`llm-plan-row-${prof.id}`}
                        className={cn(
                          "rounded-lg border px-3 py-2.5 transition",
                          isEditing
                            ? "border-accent/50 bg-accent/[0.06]"
                            : prof.active
                              ? "border-mint/30 bg-white/[0.025]"
                              : "border-line bg-white/[0.01] hover:border-line-strong",
                        )}
                      >
                        <div className="flex items-center gap-1.5">
                          <span
                            className={cn(
                              "h-2 w-2 shrink-0 rounded-full",
                              prof.configured ? "bg-mint" : "bg-amber",
                            )}
                            title={prof.configured ? t("common.configured") : t("common.notConfigured")}
                          />
                          <span className="min-w-0 flex-1 truncate text-[13px] font-medium text-slate-100">
                            {prof.name}
                          </span>
                          {prof.active ? (
                            <span className="shrink-0 rounded-full border border-accent/40 bg-accent/15 px-1.5 py-0.5 font-mono text-[10px] text-accent">
                              {t("ai.planActive")}
                            </span>
                          ) : null}
                        </div>

                        <div className="mt-1.5 flex flex-wrap items-center gap-1 text-[10px] font-mono text-slate-400">
                          <span className="rounded border border-line/80 bg-white/[0.03] px-1.5 py-0.5 uppercase">
                            {prof.protocol || "openai"}
                          </span>
                          <span className="rounded border border-line/80 bg-white/[0.02] px-1.5 py-0.5">
                            {t("ai.modelsCount", { count: profModels.length })}
                          </span>
                          {profThinking !== "off" ? (
                            <span className="inline-flex items-center gap-0.5 rounded border border-accent/30 bg-accent/10 px-1.5 py-0.5 text-accent">
                              <Brain className="h-2.5 w-2.5" />
                              {t(thinkingLabelKey(profThinking))}
                            </span>
                          ) : null}
                          {prof.api_key_hint ? (
                            <span className="ml-auto truncate text-slate-500">
                              {prof.api_key_hint}
                            </span>
                          ) : null}
                        </div>

                        <div className="mt-2 flex flex-wrap items-center gap-1">
                          {profModels.map((mId) => {
                            const regGroup = registryQuery.data?.groups.find(
                              (g) => g.profile_id === prof.id,
                            );
                            const regModel = regGroup?.models.find((m) => m.model_id === mId);
                            const isHidden =
                              regModel?.visible_in_picker === false ||
                              hiddenPickerSet.has(`${prof.id}::${mId}`) ||
                              hiddenPickerSet.has(`${prof.id}::*`);
                            const modelIsReasoning =
                              regModel?.is_reasoning ?? isReasoningModelId(mId);
                            return (
                              <span
                                key={mId}
                                className={cn(
                                  "inline-flex items-center gap-1 rounded border px-1.5 py-0.5 font-mono text-[11px]",
                                  isHidden && "opacity-55",
                                  prof.active && mId === catalog.llm.model
                                    ? "border-accent/40 bg-accent/10 text-accent"
                                    : "border-line/70 bg-white/[0.02] text-slate-400",
                                )}
                              >
                                <span className={cn("max-w-[140px] truncate", isHidden && "line-through")}>
                                  {mId}
                                </span>
                                {modelIsReasoning ? (
                                  <Brain className="h-2.5 w-2.5 shrink-0 text-accent/80" />
                                ) : null}
                                <button
                                  type="button"
                                  data-testid={`toggle-model-visible-${prof.id}-${mId}`}
                                  disabled={togglePickerVisibility.isPending}
                                  onClick={() =>
                                    togglePickerVisibility.mutate({
                                      profile_id: prof.id,
                                      model_id: mId,
                                      visible: isHidden,
                                    })
                                  }
                                  title={
                                    isHidden
                                      ? t("ai.modelHiddenInChat")
                                      : t("ai.modelVisibleInChat")
                                  }
                                  className={cn(
                                    "rounded p-0.5 transition hover:text-accent disabled:opacity-50",
                                    isHidden ? "text-amber" : "text-slate-500",
                                  )}
                                >
                                  {isHidden ? (
                                    <EyeOff className="h-2.5 w-2.5" />
                                  ) : (
                                    <Eye className="h-2.5 w-2.5" />
                                  )}
                                </button>
                              </span>
                            );
                          })}
                        </div>

                        <div className="mt-2.5 flex flex-wrap items-center gap-1.5 border-t border-line/50 pt-2">
                          {!prof.active ? (
                            <button
                              type="button"
                              data-testid={`use-plan-${prof.id}`}
                              onClick={() => switchPlan.mutate(prof)}
                              disabled={switchPlan.isPending}
                              className="rounded-md border border-accent/40 bg-accent/10 px-2 py-0.5 text-[12px] text-accent transition hover:bg-accent/20"
                            >
                              {t("ai.planUse")}
                            </button>
                          ) : null}
                          <button
                            type="button"
                            data-testid={`edit-plan-${prof.id}`}
                            onClick={() => {
                              setLlm(draftFromProfile(catalog, prof));
                              setResults((prev) => ({ ...prev, llm: undefined }));
                            }}
                            className={cn(
                              "rounded-md border px-2 py-0.5 text-[12px] transition",
                              isEditing
                                ? "border-accent/50 bg-accent/15 text-accent"
                                : "border-line bg-white/[0.04] text-slate-200 hover:border-line-strong hover:bg-white/[0.08]",
                            )}
                          >
                            {t("common.edit")}
                          </button>
                          {catalog.llm_profiles!.length > 1 && !prof.active ? (
                            <button
                              type="button"
                              data-testid={`delete-plan-${prof.id}`}
                              onClick={() => deletePlan.mutate(prof.id)}
                              disabled={deletePlan.isPending}
                              className="ml-auto rounded-md px-1.5 py-0.5 text-[12px] text-rose/80 transition hover:bg-rose/10 hover:text-rose"
                            >
                              {t("common.delete")}
                            </button>
                          ) : null}
                        </div>
                      </div>
                    );
                  })}
                </div>
              ) : null}

              {(() => {
                const envGroups = (registryQuery.data?.groups ?? []).filter(
                  (g) => g.source === "env",
                );
                if (envGroups.length === 0) return null;
                return (
                  <div
                    data-testid="env-discovered-providers"
                    className="space-y-1.5 border-t border-line/70 pt-2.5"
                  >
                    <div className="font-mono text-[10px] uppercase tracking-[0.08em] text-slate-500">
                      {t("ai.envDiscoveredTitle")}
                    </div>
                    {envGroups.map((group) => {
                      const groupHidden =
                        Boolean(group.hidden_in_picker) ||
                        hiddenPickerSet.has(`${group.profile_id}::*`);
                      return (
                        <div
                          key={group.profile_id}
                          className={cn(
                            "flex items-center justify-between gap-2 rounded-lg border border-dashed border-line bg-white/[0.015] px-2.5 py-2",
                            groupHidden && "opacity-60",
                          )}
                        >
                          <div className="min-w-0">
                            <div className="flex items-center gap-1.5">
                              <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-mint" />
                              <span className="truncate text-[12px] text-slate-200">
                                {group.name}
                              </span>
                              <span className="rounded border border-mint/30 bg-mint/10 px-1 py-0.5 font-mono text-[9px] text-mint">
                                {t("ai.envSourceBadge")}
                              </span>
                            </div>
                            <div className="mt-0.5 truncate font-mono text-[10px] text-slate-500">
                              {group.models.map((m) => m.model_id).slice(0, 2).join(", ")}
                            </div>
                          </div>
                          <div className="flex shrink-0 items-center gap-1">
                            <button
                              type="button"
                              data-testid={`toggle-env-visible-${group.profile_id}`}
                              disabled={togglePickerVisibility.isPending}
                              onClick={() =>
                                togglePickerVisibility.mutate({
                                  profile_id: group.profile_id,
                                  model_id: null,
                                  visible: groupHidden,
                                })
                              }
                              title={t("ai.envToggleVisible")}
                              className={cn(
                                "rounded-md border p-1 transition disabled:opacity-50",
                                groupHidden
                                  ? "border-amber/30 bg-amber/10 text-amber hover:border-accent/40 hover:text-accent"
                                  : "border-line bg-white/[0.04] text-slate-300 hover:border-accent/40 hover:text-accent",
                              )}
                            >
                              {groupHidden ? (
                                <EyeOff className="h-3 w-3" />
                              ) : (
                                <Eye className="h-3 w-3" />
                              )}
                            </button>
                            <button
                              type="button"
                              onClick={() => handleStartImportEnvGroup(group)}
                              className="shrink-0 rounded-md border border-line bg-white/[0.04] px-2 py-1 text-[11px] text-slate-200 transition hover:border-accent/40 hover:text-accent"
                            >
                              {t("ai.envImportPlan")}
                            </button>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                );
              })()}
            </aside>

            {/* 右栏：Provider 配置工作区 */}
            <div className="min-w-0">
              <ProviderCard
                kind="llm"
                title={t("ai.llm")}
                draft={llm}
                preset={llmPreset}
                providers={catalog.catalog.llm}
                result={results.llm}
                testing={test.isPending && test.variables === "llm"}
                onChange={setLlm}
                onProvider={(id) => applyProvider("llm", id)}
                onTest={() => test.mutate("llm")}
                actions={formActions}
                keySet={
                  llm.isNewProfile
                    ? false
                    : (llm.savedKeySet ?? catalog.llm.api_key_set)
                }
                keyHint={
                  llm.isNewProfile
                    ? null
                    : (llm.savedKeyHint !== undefined ? llm.savedKeyHint : catalog.llm.api_key_hint)
                }
              >
                {llmPreset ? (
                  <ModelDirectorySection
                    embedded
                    provider={llmPreset}
                    baseUrl={llm.baseUrl}
                    apiKey={llm.apiKey}
                    activeModel={llm.model}
                    onPickActive={(modelId) =>
                      setLlm({
                        ...llm,
                        model: modelId,
                        models: dedupeModels(modelId, llm.models),
                      })
                    }
                  />
                ) : null}
              </ProviderCard>
            </div>
          </div>
        ) : null}
        {role === "embedding" ? (
          <>
            <ProviderCard
              kind="embedding"
              title={t("ai.embedding")}
              draft={embedding}
              preset={providerOf(catalog, "embedding", embedding.provider)}
              providers={catalog.catalog.embedding}
              result={results.embedding}
              testing={test.isPending && test.variables === "embedding"}
              onChange={(value) => {
                setEmbedding(value);
                setEmbeddingDirty(true);
              }}
              onProvider={(id) => applyProvider("embedding", id)}
              onTest={() => test.mutate("embedding")}
          actions={formActions}
              keySet={catalog.embedding.api_key_set}
              keyHint={catalog.embedding.api_key_hint}
              extra={
                <p className="text-[12px] leading-relaxed text-slate-500">
                  {t("ai.embeddingHint")} · {t("ai.dims", { dim: catalog.embedding.dim })}
                </p>
              }
            />
          </>
        ) : null}
        {role === "web_fetch" ? (
          <div className="rounded-xl border border-line bg-white/[0.02] p-4 space-y-3">
            <div>
              <div className="text-[14px] font-medium text-slate-100">{t("ai.webFetch")}</div>
              <p className="mt-1 text-[12px] leading-relaxed text-slate-500">
                {t("ai.webFetchHint")}
              </p>
            </div>

            <div className="grid gap-3 md:grid-cols-2">
              <div>
                <Label>{t("ai.webFetchUrl")}</Label>
                <Input
                  data-testid="web-fetch-url-input"
                  value={webFetch.url}
                  onChange={(e) => {
                    setWebFetch({ ...webFetch, url: e.target.value });
                    setResults((prev) => ({ ...prev, web_fetch: undefined }));
                  }}
                  placeholder={DEFAULT_WEB_FETCH_URL}
                  className="font-mono"
                />
                <p className="mt-1 text-[12px] text-slate-500">{t("ai.webFetchUrlHint")}</p>
              </div>

              <div>
                <Label>{t("ai.apiKey")}</Label>
                <Input
                  type="password"
                  data-testid="web-fetch-key-input"
                  value={webFetch.apiKey}
                  onChange={(e) => {
                    setWebFetch({ ...webFetch, apiKey: e.target.value });
                    setResults((prev) => ({ ...prev, web_fetch: undefined }));
                  }}
                  placeholder={
                    catalog.web_fetch?.api_key_set && catalog.web_fetch?.api_key_hint
                      ? t("ai.keySaved", { hint: catalog.web_fetch.api_key_hint })
                      : t("ai.webFetchKeyPlaceholder")
                  }
                  className="font-mono"
                />
                <p className="mt-1 text-[12px] text-slate-500">
                  {catalog.web_fetch?.api_key_set && catalog.web_fetch?.api_key_hint
                    ? t("ai.keyEnvHintSaved", { hint: catalog.web_fetch.api_key_hint })
                    : t("ai.webFetchKeyFallbackHint")}
                </p>
              </div>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-2 border-t border-line pt-3">
              <div className="flex flex-wrap items-center gap-2">
                <Button
                  variant="secondary"
                  size="sm"
                  className="text-[13px]"
                  data-testid="web-fetch-test-btn"
                  onClick={() => test.mutate("web_fetch")}
                  loading={test.isPending && test.variables === "web_fetch"}
                >
                  {t("ai.test")}
                </Button>
                {results.web_fetch ? (
                  <span
                    className={cn(
                      "text-[12px] font-mono",
                      results.web_fetch.ok ? "text-mint" : "text-rose",
                    )}
                  >
                    {results.web_fetch.ok
                      ? t("ai.testOk", {
                          ms: results.web_fetch.latency_ms,
                          detail: results.web_fetch.detail,
                        })
                      : `${t("ai.testFailed")}: ${results.web_fetch.detail}`}
                  </span>
                ) : null}
              </div>
              <div className="flex items-center gap-2">{formActions}</div>
            </div>
          </div>
        ) : null}
      </div>

      {embeddingDirty && workspaceId ? (
        <div className="mt-4 flex items-center gap-2 border-t border-line pt-4">
          <Button variant="secondary" onClick={() => reindex.mutate()} loading={reindex.isPending}>
            <RefreshCw className="h-3.5 w-3.5" />
            {t("ai.reindex")}
          </Button>
        </div>
      ) : null}
    </section>
  );
}

function ProviderCard({
  kind,
  title,
  draft,
  preset,
  providers,
  result,
  testing,
  onChange,
  onProvider,
  onTest,
  keySet,
  keyHint,
  extra,
  children,
  actions,
}: {
  kind: Kind;
  title: string;
  draft: Draft;
  preset?: AIProvider;
  providers: AIProvider[];
  result?: AITestResult;
  testing: boolean;
  onChange: (draft: Draft) => void;
  onProvider: (id: string) => void;
  onTest: () => void;
  keySet: boolean;
  keyHint: string | null;
  extra?: React.ReactNode;
  children?: React.ReactNode;
  actions?: React.ReactNode;
}) {
  const { t } = useI18n();
  const qc = useQueryClient();
  const isCustom = preset?.custom ?? false;
  // 非 LLM 角色沿用预设 requires_key；LLM 角色由鉴权方式选择器决定是否显示密钥框。
  const showKey = isCustom ? true : (preset?.requires_key ?? true);

  const [customOpen, setCustomOpen] = useState(false);
  const [roleModelsOpen, setRoleModelsOpen] = useState(() =>
    kind === "llm" && hasAnyRoleModel(draft.roleModels),
  );
  const [customName, setCustomName] = useState("");
  const [newModelInput, setNewModelInput] = useState("");
  const [providerCategory, setProviderCategory] = useState<
    "all" | "domestic" | "global" | "gateway"
  >("all");
  const [providerQuery, setProviderQuery] = useState("");
  const [liveModels, setLiveModels] = useState<ModelFetchItem[]>([]);
  const [liveFetching, setLiveFetching] = useState(false);
  const [liveFetchError, setLiveFetchError] = useState("");

  useEffect(() => {
    setLiveModels([]);
    setLiveFetchError("");
  }, [draft.profileId, draft.provider]);

  const fetchLivePlanModels = async () => {
    if (typeof api.fetchModels !== "function" || !draft.provider.trim()) return;
    setLiveFetching(true);
    setLiveFetchError("");
    try {
      const res = await api.fetchModels({
        provider_id: draft.provider,
        profile_id: draft.profileId,
        base_url: draft.baseUrl.trim() || undefined,
        api_key: draft.apiKey.trim() || undefined,
        protocol: draft.protocol,
        auth_type: draft.authType,
      });
      if (res.error) {
        setLiveFetchError(res.error);
        setLiveModels([]);
      } else if (!res.models || res.models.length === 0) {
        setLiveFetchError(t("ai.liveFetchEmpty"));
        setLiveModels([]);
      } else {
        setLiveModels(res.models);
        qc.invalidateQueries({ queryKey: ["ai-registry"] });
        qc.invalidateQueries({ queryKey: ["ai-models"] });
      }
    } catch (error) {
      setLiveFetchError(error instanceof Error ? error.message : t("ai.liveFetchFailed"));
      setLiveModels([]);
    } finally {
      setLiveFetching(false);
    }
  };

  const addModelToPlan = (rawModel: string) => {
    const m = rawModel.trim();
    if (!m) return;
    const currentModels = draft.models ?? [];
    const nextModels = currentModels.includes(m) ? currentModels : [...currentModels, m];
    const nextPrimary = draft.model.trim() || m;
    onChange({
      ...draft,
      model: nextPrimary,
      models: dedupeModels(nextPrimary, nextModels),
    });
    setNewModelInput("");
  };

  const removeModelFromPlan = (modelId: string) => {
    const remaining = (draft.models ?? []).filter((m) => m !== modelId);
    if (remaining.length === 0) return;
    const nextPrimary = draft.model === modelId ? remaining[0] : draft.model;
    onChange({
      ...draft,
      model: nextPrimary,
      models: remaining,
    });
  };

  // 对齐 DSH：界面留空时凭据可由环境变量提供，提示里写出变量名。
  const envKeys = preset?.env_keys ?? [];
  const envHint = envKeys.length ? envKeys[0] : "";

  const protocolSelect = (
    <div>
      <Label>{t("ai.protocol")}</Label>
      <select
        aria-label={t("ai.protocol")}
        data-testid="llm-protocol-select"
        value={draft.protocol}
        onChange={(event) => onChange({ ...draft, protocol: event.target.value })}
        className="h-9 w-full rounded-lg border border-line bg-white/[0.04] px-2.5 text-[13px] text-slate-200 outline-none focus:border-accent/40"
      >
        <option value="openai" className="bg-ink-850">OpenAI Chat Completions</option>
        <option value="responses" className="bg-ink-850">OpenAI Responses</option>
        <option value="anthropic" className="bg-ink-850">Anthropic Messages</option>
      </select>
    </div>
  );

  return (
    <div className="rounded-xl border border-line bg-white/[0.02] p-4">
      <div className="flex items-center justify-between">
        <span className="text-ui font-medium text-slate-200" style={{ display: "none" }}>{title}</span>
        {preset?.docs_url ? (
          <a
            href={preset.docs_url}
            target="_blank"
            rel="noreferrer"
            className="inline-flex items-center gap-1 font-mono text-[12px] uppercase tracking-[0.06em] text-slate-500 transition hover:text-accent"
          >
            {t("ai.docs")}
            <ExternalLink className="h-3 w-3" />
          </a>
        ) : null}
      </div>

      <div className="mt-3 space-y-3">
        {kind === "llm" ? (
          <div className="inline-flex rounded-lg border border-line bg-white/[0.03] p-0.5">
            {[
              { custom: false, label: t("ai.tabPreset") },
              { custom: true, label: t("ai.tabCustom") },
            ].map((item) => {
              const active = isCustom === item.custom;
              return (
                <button
                  key={String(item.custom)}
                  type="button"
                  onClick={() => {
                    if (item.custom) {
                      const custom = providers.find((provider) => provider.custom);
                      if (custom) onProvider(custom.id);
                      return;
                    }
                    const preset = providers.find((provider) => !provider.custom);
                    if (preset) onProvider(preset.id);
                  }}
                  aria-pressed={active}
                  className={cn(
                    "rounded-md px-3 py-1.5 text-[13px] transition",
                    active
                      ? "bg-white/[0.09] text-slate-100"
                      : "text-slate-500 hover:text-slate-300",
                  )}
                >
                  {item.label}
                </button>
              );
            })}
          </div>
        ) : null}

        {isCustom ? (
          <div className="space-y-2.5">
            <div>
              <Label>{t("ai.providerId")}</Label>
              <Input
                value={draft.provider}
                onChange={(event) => onChange({ ...draft, provider: event.target.value })}
                placeholder="acme-gateway"
                className="h-9 font-mono text-[13px]"
                spellCheck={false}
              />
              <p className="mt-1 text-[12px] leading-relaxed text-slate-500">
                {t("ai.providerIdHint")}
              </p>
            </div>
            <div>
              <Label>{t("ai.displayName")}</Label>
              <Input
                value={customName}
                onChange={(event) => setCustomName(event.target.value)}
                placeholder={t("ai.displayName")}
                className="h-9 text-[13px]"
              />
            </div>
            <div>
              <Label>{t("ai.baseUrl")}</Label>
              <Input
                value={draft.baseUrl}
                onChange={(event) => onChange({ ...draft, baseUrl: event.target.value })}
                placeholder="https://gateway.example/v1"
                className="h-9 font-mono text-[13px]"
                spellCheck={false}
              />
              <p className="mt-1 text-[12px] leading-relaxed text-slate-500">
                {t("ai.baseUrlHint")}
              </p>
            </div>
            <div>
              <Label>{t("ai.model")}</Label>
              <Input
                aria-label={t("ai.model")}
                value={draft.model}
                onChange={(event) => onChange({ ...draft, model: event.target.value })}
                placeholder={t("ai.modelPlaceholder")}
                className="h-9 font-mono text-[13px]"
                spellCheck={false}
              />
            </div>
            {protocolSelect}
          </div>
        ) : null}

        <div className={isCustom ? "hidden" : undefined}>
          <Label>{t("ai.provider")}</Label>
          {kind === "llm" ? (
            <>
              <div className="mt-1 flex flex-wrap items-center gap-1.5">
                <div
                  role="group"
                  aria-label={t("ai.providerGridLabel")}
                  className="inline-flex flex-wrap rounded-lg border border-line bg-white/[0.03] p-0.5"
                >
                  {(
                    [
                      { id: "all", label: t("ai.catAll") },
                      { id: "domestic", label: t("ai.catDomestic") },
                      { id: "global", label: t("ai.catGlobal") },
                      { id: "gateway", label: t("ai.catGateway") },
                    ] as const
                  ).map((cat) => (
                    <button
                      key={cat.id}
                      type="button"
                      data-testid={`provider-cat-${cat.id}`}
                      onClick={() => setProviderCategory(cat.id)}
                      className={cn(
                        "rounded-md px-2 py-0.5 text-[11px] transition",
                        providerCategory === cat.id
                          ? "bg-white/[0.1] text-slate-100"
                          : "text-slate-500 hover:text-slate-300",
                      )}
                    >
                      {cat.label}
                    </button>
                  ))}
                </div>
                <div className="relative flex-1 min-w-[130px]">
                  <Search className="pointer-events-none absolute left-2 top-1/2 h-3 w-3 -translate-y-1/2 text-slate-500" />
                  <input
                    type="text"
                    data-testid="llm-provider-search"
                    value={providerQuery}
                    onChange={(event) => setProviderQuery(event.target.value)}
                    placeholder={t("ai.providerSearchPlaceholder")}
                    className="h-7 w-full rounded-lg border border-line bg-white/[0.03] pl-6.5 pr-6 text-[11px] text-slate-200 placeholder:text-slate-500 outline-none focus:border-accent/40"
                    spellCheck={false}
                  />
                  {providerQuery ? (
                    <button
                      type="button"
                      onClick={() => setProviderQuery("")}
                      aria-label={t("common.clear")}
                      className="absolute right-1.5 top-1/2 -translate-y-1/2 text-slate-500 hover:text-slate-200"
                    >
                      <X className="h-3 w-3" />
                    </button>
                  ) : null}
                </div>
              </div>
              <div
                role="group"
                aria-label={t("ai.providerGridLabel")}
                data-testid="llm-provider-grid"
                className="mt-1.5 grid max-h-60 grid-cols-1 gap-1.5 overflow-y-auto pr-0.5 sm:grid-cols-2"
              >
                {providers
                  .filter((p) => {
                    if (p.custom) return false;
                    const cat = p.category || "domestic";
                    const matchesCategory =
                      providerCategory === "all" ||
                      cat === providerCategory ||
                      (providerCategory === "gateway" && cat === "local") ||
                      (providerCategory === "global" && cat === "primary");
                    if (!matchesCategory) return false;
                    const q = providerQuery.trim().toLowerCase();
                    if (!q) return true;
                    const label = localize(t, `prov.${p.id}.label`, p.label).toLowerCase();
                    return (
                      label.includes(q) ||
                      p.id.toLowerCase().includes(q) ||
                      (p.protocol || "openai").toLowerCase().includes(q)
                    );
                  })
                  .map((provider) => {
                    const selected = draft.provider === provider.id;
                    const label = localize(t, `prov.${provider.id}.label`, provider.label);
                    const proto = provider.protocol || "openai";
                    return (
                      <button
                        key={provider.id}
                        type="button"
                        data-testid={`provider-card-${provider.id}`}
                        aria-pressed={selected}
                        onClick={() => onProvider(provider.id)}
                        className={cn(
                          "flex flex-col items-start rounded-lg border px-2.5 py-2 text-left transition",
                          selected
                            ? "border-accent/55 bg-accent/12 text-slate-100"
                            : "border-line bg-white/[0.02] text-slate-300 hover:border-line-strong hover:bg-white/[0.05]",
                        )}
                      >
                        <div className="flex w-full items-center justify-between gap-1">
                          <span className="truncate text-[12px] font-medium">{label}</span>
                          {selected ? <Check className="h-3 w-3 shrink-0 text-accent" /> : null}
                        </div>
                        <div className="mt-0.5 flex w-full items-center gap-1 font-mono text-[10px] text-slate-500">
                          <span className="truncate">{provider.id}</span>
                          {provider.models.length > 0 ? (
                            <span className="shrink-0">· {provider.models.length}</span>
                          ) : null}
                          {proto !== "openai" ? (
                            <span className="ml-auto shrink-0 rounded border border-line/80 bg-white/[0.03] px-1 text-[9px] uppercase text-slate-400">
                              {proto}
                            </span>
                          ) : null}
                        </div>
                      </button>
                    );
                  })}
              </div>
              <select
                aria-label={t("ai.provider")}
                value={draft.provider}
                onChange={(event) => onProvider(event.target.value)}
                className="sr-only"
              >
                {providers.map((provider) => (
                  <option key={provider.id} value={provider.id}>
                    {localize(t, `prov.${provider.id}.label`, provider.label)}
                  </option>
                ))}
              </select>
            </>
          ) : (
            <div className="relative">
              <select
                aria-label={t("ai.provider")}
                value={draft.provider}
                onChange={(event) => onProvider(event.target.value)}
                className="w-full appearance-none rounded-lg border border-line bg-white/[0.03] py-2 pl-2.5 pr-8 text-[13px] text-slate-200 outline-none transition hover:border-line-strong focus:border-accent/40"
              >
                {providers.map((provider) => (
                  <option key={provider.id} value={provider.id} className="bg-ink-850">
                    {localize(t, `prov.${provider.id}.label`, provider.label)}
                  </option>
                ))}
              </select>
              <ChevronDown className="pointer-events-none absolute right-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-500" />
            </div>
          )}
          <p className="mt-1 text-[12px] leading-relaxed text-slate-500">
            {isCustom ? t("ai.tabCustomHint") : t("ai.tabPresetHint")}
          </p>
          {preset?.description ? (
            <p className="mt-1 text-[12px] leading-relaxed text-slate-500">
              {localize(t, `prov.${preset.id}.desc`, preset.description)}
            </p>
          ) : null}
        </div>

        {kind === "llm" ? (
          <div className="space-y-3 rounded-lg border border-line/70 bg-white/[0.015] p-3.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="inline-flex items-center gap-1.5 rounded-full border border-accent/40 bg-accent/10 px-2.5 py-0.5 font-mono text-[12px] text-accent">
                <Sparkles className="h-3 w-3" />
                {draft.isNewProfile
                  ? t("ai.planNewBadge")
                  : t("ai.planEditingBadge", {
                      name:
                        draft.profileName ||
                        localize(t, `prov.${draft.provider}.label`, preset?.label ?? draft.provider),
                    })}
              </span>
            </div>

            <div>
              <Label>{t("ai.planName")}</Label>
              <Input
                data-testid="llm-plan-name-input"
                value={draft.profileName ?? ""}
                onChange={(event) =>
                  onChange({ ...draft, profileName: event.target.value })
                }
                placeholder={t("ai.planNamePlaceholder")}
                className="h-9 text-[13px]"
              />
            </div>

            <div>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <Label>{t("ai.planModels")}</Label>
                <button
                  type="button"
                  data-testid="llm-plan-fetch-models-btn"
                  disabled={liveFetching}
                  onClick={() => void fetchLivePlanModels()}
                  className="inline-flex items-center gap-1 rounded-md border border-line bg-white/[0.03] px-2 py-0.5 font-mono text-[11px] text-slate-300 transition hover:border-accent/45 hover:text-accent disabled:opacity-50"
                >
                  <RefreshCw className={cn("h-3 w-3", liveFetching && "animate-spin text-accent")} />
                  <span>{liveFetching ? t("ai.liveFetchingBtn") : t("ai.liveFetchBtn")}</span>
                </button>
              </div>
              <div className="mt-1 flex flex-wrap items-center gap-1.5">
                {dedupeModels(draft.model, draft.models).map((mId) => {
                  const isPrimary = mId === draft.model;
                  const reasoning = isReasoningModelId(mId);
                  return (
                    <span
                      key={mId}
                      className={cn(
                        "inline-flex items-center gap-1 rounded-md border px-2.5 py-1 font-mono text-[12px] transition",
                        isPrimary
                          ? "border-accent/50 bg-accent/15 text-accent font-medium"
                          : "border-line bg-white/[0.03] text-slate-300 hover:border-line-strong",
                      )}
                    >
                      <button
                        type="button"
                        onClick={() =>
                          onChange({
                            ...draft,
                            model: mId,
                            models: dedupeModels(mId, draft.models),
                          })
                        }
                        title={t("ai.dirUseAsChat")}
                        className="inline-flex items-center gap-1 truncate"
                      >
                        <span>{mId}</span>
                        {reasoning ? (
                          <span className="rounded bg-accent/15 px-1 py-0.5 text-[10px] text-accent">
                            {t("ai.capReasoning")}
                          </span>
                        ) : null}
                      </button>
                      {isPrimary ? (
                        <Check className="h-3 w-3 shrink-0 text-accent" />
                      ) : null}
                      {dedupeModels(draft.model, draft.models).length > 1 ? (
                        <button
                          type="button"
                          onClick={() => removeModelFromPlan(mId)}
                          className="ml-0.5 rounded p-0.5 text-slate-500 transition hover:bg-white/[0.08] hover:text-rose"
                          aria-label={t("common.remove")}
                        >
                          <X className="h-3 w-3" />
                        </button>
                      ) : null}
                    </span>
                  );
                })}
              </div>
              <p className="mt-1 text-[12px] text-slate-500">{t("ai.planModelsHint")}</p>

              {preset && preset.models.length > 0 ? (
                <div className="mt-2 flex flex-wrap items-center gap-1.5">
                  <span className="text-[12px] text-slate-500">{t("ai.planPresetModels")}</span>
                  {preset.models.map((pm) => {
                    const included = dedupeModels(draft.model, draft.models).includes(pm.id);
                    const reasoning = isReasoningModelId(pm.id);
                    return (
                      <button
                        key={pm.id}
                        type="button"
                        onClick={() => {
                          if (included) {
                            removeModelFromPlan(pm.id);
                          } else {
                            addModelToPlan(pm.id);
                          }
                        }}
                        className={cn(
                          "inline-flex items-center gap-1 rounded border px-2 py-0.5 font-mono text-[12px] transition",
                          included
                            ? "border-accent/40 bg-accent/10 text-accent"
                            : "border-line bg-white/[0.02] text-slate-400 hover:border-line-strong hover:text-slate-200",
                        )}
                      >
                        <span>
                          {included ? "✓ " : "+ "}
                          {pm.id}
                        </span>
                        {reasoning ? (
                          <Brain className="h-2.5 w-2.5 shrink-0 opacity-80" />
                        ) : null}
                      </button>
                    );
                  })}
                </div>
              ) : null}

              {liveFetchError ? (
                <p
                  data-testid="llm-plan-live-error"
                  className="mt-2 font-mono text-[11px] text-rose"
                >
                  {t("ai.liveFetchFailed")}: {liveFetchError}
                </p>
              ) : null}

              {liveModels.length > 0 ? (
                <div
                  data-testid="llm-plan-live-models"
                  className="mt-2 rounded-lg border border-accent/25 bg-accent/[0.04] p-2 space-y-1.5"
                >
                  <div className="text-[11px] text-slate-400">
                    {t("ai.liveFetchedList", { count: liveModels.length })}
                  </div>
                  <div className="flex max-h-36 flex-wrap items-center gap-1.5 overflow-y-auto">
                    {liveModels.map((lm) => {
                      const included = dedupeModels(draft.model, draft.models).includes(lm.model_id);
                      const reasoning = lm.is_reasoning ?? isReasoningModelId(lm.model_id);
                      return (
                        <button
                          key={lm.model_id}
                          type="button"
                          onClick={() => {
                            if (included) {
                              removeModelFromPlan(lm.model_id);
                            } else {
                              addModelToPlan(lm.model_id);
                            }
                          }}
                          className={cn(
                            "inline-flex items-center gap-1 rounded border px-2 py-0.5 font-mono text-[11px] transition",
                            included
                              ? "border-accent/45 bg-accent/15 text-accent"
                              : "border-line bg-white/[0.03] text-slate-300 hover:border-line-strong",
                          )}
                        >
                          <span>
                            {included ? "✓ " : "+ "}
                            {lm.model_id}
                          </span>
                          {lm.suggested_context_tokens ? (
                            <span className="text-[9px] text-slate-500">
                              {Math.round(lm.suggested_context_tokens / 1000)}K
                            </span>
                          ) : null}
                          {reasoning ? <Brain className="h-2.5 w-2.5 shrink-0 opacity-80" /> : null}
                        </button>
                      );
                    })}
                  </div>
                </div>
              ) : null}

              <div className="mt-2 flex items-center gap-1.5">
                <Input
                  data-testid="llm-plan-add-model-input"
                  value={newModelInput}
                  onChange={(event) => setNewModelInput(event.target.value)}
                  onKeyDown={(event) => {
                    if (event.key === "Enter" && newModelInput.trim()) {
                      event.preventDefault();
                      addModelToPlan(newModelInput);
                    }
                  }}
                  placeholder={t("ai.planAddModelPlaceholder")}
                  className="h-8 font-mono text-[12px]"
                  spellCheck={false}
                />
                <Button
                  type="button"
                  variant="secondary"
                  size="sm"
                  className="text-[13px]"
                  data-testid="llm-plan-add-model-btn"
                  disabled={!newModelInput.trim()}
                  onClick={() => addModelToPlan(newModelInput)}
                >
                  <Plus className="h-3.5 w-3.5" />
                  {t("ai.planAddModelBtn")}
                </Button>
              </div>
            </div>

            <div data-testid="llm-thinking-level-group">
              <Label>{t("ai.thinkingLevel")}</Label>
              <div
                role="group"
                aria-label={t("ai.thinkingLevel")}
                className="mt-1 inline-flex flex-wrap rounded-lg border border-line bg-white/[0.03] p-0.5"
              >
                {(
                  [
                    { value: "off", label: t("ai.thinkingOff") },
                    { value: "low", label: t("ai.thinkingLow") },
                    { value: "medium", label: t("ai.thinkingMedium") },
                    { value: "high", label: t("ai.thinkingHigh") },
                  ] as const
                ).map((item) => {
                  const active = draft.thinkingLevel === item.value;
                  return (
                    <button
                      key={item.value}
                      type="button"
                      data-testid={`thinking-level-${item.value}`}
                      aria-pressed={active}
                      onClick={() =>
                        onChange({
                          ...draft,
                          thinkingLevel: item.value,
                          thinkingLevelDirty: true,
                        })
                      }
                      className={cn(
                        "rounded-md px-2.5 py-1 text-[12px] transition",
                        active
                          ? "bg-accent/15 text-accent font-medium"
                          : "text-slate-500 hover:text-slate-300",
                      )}
                    >
                      {item.label}
                    </button>
                  );
                })}
              </div>
              <p className="mt-1 text-[12px] leading-relaxed text-slate-500">
                {isReasoningModelId(draft.model)
                  ? t("ai.thinkingLevelHint")
                  : t("ai.thinkingNonReasoningHint")}
              </p>
            </div>
          </div>
        ) : null}

        {kind === "llm" ? (
          <div>
            <Label>{t("ai.authType")}</Label>
            <div
              role="group"
              aria-label={t("ai.authType")}
              className="inline-flex flex-wrap rounded-lg border border-line bg-white/[0.03] p-0.5"
            >
              {(
                [
                  { value: "api_key", label: t("ai.authApiKey") },
                  { value: "oauth", label: t("ai.authOauth") },
                  { value: "none", label: t("ai.authNone") },
                ] as const
              ).map((item) => {
                const active = draft.authType === item.value;
                return (
                  <button
                    key={item.value}
                    type="button"
                    onClick={() => onChange({ ...draft, authType: item.value })}
                    aria-pressed={active}
                    data-testid={`auth-type-${item.value}`}
                    className={cn(
                      "rounded-md px-2.5 py-1 text-[13px] transition",
                      active
                        ? "bg-white/[0.09] text-slate-100"
                        : "text-slate-500 hover:text-slate-300",
                    )}
                  >
                    {item.label}
                  </button>
                );
              })}
            </div>
          </div>
        ) : null}

        {kind === "llm" ? (
          draft.authType === "none" ? (
            <p className="text-[12px] leading-relaxed text-slate-500" data-testid="auth-none-hint">
              {t("ai.authNoneHint")}
            </p>
          ) : draft.authType === "oauth" ? (
            <div>
              <Label hint={keySet && keyHint ? t("ai.keySaved", { hint: keyHint }) : undefined}>
                {t("ai.oauthToken")}
              </Label>
              <Input
                type="password"
                aria-label={t("ai.oauthToken")}
                value={draft.apiKey}
                onChange={(event) => onChange({ ...draft, apiKey: event.target.value })}
                placeholder={keySet ? "••••••••" : t("ai.oauthTokenPlaceholder")}
                className="h-9 font-mono text-[13px]"
                autoComplete="off"
                spellCheck={false}
              />
              <p className="mt-1 text-[12px] leading-relaxed text-slate-500">
                {keySet
                  ? t("ai.oauthSavedHint", { hint: keyHint ?? "••••" })
                  : t("ai.oauthHint")}
              </p>
            </div>
          ) : (
            <div>
              <Label hint={keySet && keyHint ? t("ai.keySaved", { hint: keyHint }) : undefined}>
                {t("ai.apiKey")}
              </Label>
              <Input
                type="password"
                aria-label={t("ai.apiKey")}
                value={draft.apiKey}
                onChange={(event) => onChange({ ...draft, apiKey: event.target.value })}
                placeholder={
                  keySet
                    ? "••••••••"
                    : envHint
                      ? t("ai.keyEnvPlaceholderNamed", { env: envHint })
                      : t("ai.keyEnvPlaceholder")
                }
                className="h-9 font-mono text-[13px]"
                autoComplete="off"
                spellCheck={false}
              />
              <p
                className={cn(
                  "mt-1 text-[12px] leading-relaxed",
                  keySet ? "text-slate-500" : envHint ? "text-amber/80" : "text-slate-500",
                )}
              >
                {keySet
                  ? t("ai.keyEnvHintSaved", { hint: keyHint ?? "••••" })
                  : envHint
                    ? t("ai.keyEnvWarn", { env: envHint })
                    : t("ai.keyEnvHint")}
              </p>
            </div>
          )
        ) : showKey ? (
          <div>
            <Label hint={keySet && keyHint ? t("ai.keySaved", { hint: keyHint }) : undefined}>
              {t("ai.apiKey")}
            </Label>
            <Input
              type="password"
              aria-label={t("ai.apiKey")}
              value={draft.apiKey}
              onChange={(event) => onChange({ ...draft, apiKey: event.target.value })}
              placeholder={
                keySet
                  ? "••••••••"
                  : envHint
                    ? t("ai.keyEnvPlaceholderNamed", { env: envHint })
                    : t("ai.keyEnvPlaceholder")
              }
              className="h-9 font-mono text-[13px]"
              autoComplete="off"
              spellCheck={false}
            />
            <p
              className={cn(
                "mt-1 text-[12px] leading-relaxed",
                keySet ? "text-slate-500" : envHint ? "text-amber/80" : "text-slate-500",
              )}
            >
              {keySet
                ? t("ai.keyEnvHintSaved", { hint: keyHint ?? "••••" })
                : envHint
                  ? t("ai.keyEnvWarn", { env: envHint })
                  : t("ai.keyEnvHint")}
            </p>
          </div>
        ) : (
          <p className="text-[12px] text-slate-600">{t("ai.keyOptional")}</p>
        )}

        {/* 自定义设置（默认折叠）：协议、API 地址与模型目录 */}
        <div className={cn("rounded-lg border border-line/70", isCustom && "hidden")}>
          <button
            type="button"
            onClick={() => setCustomOpen((value) => !value)}
            aria-expanded={customOpen}
            className="flex w-full items-center gap-1 px-3 py-2 text-left text-[13px] text-slate-300 transition hover:text-slate-100"
          >
            <ChevronDown
              className={cn(
                "h-3 w-3 shrink-0 text-slate-500 transition",
                customOpen ? "rotate-0" : "-rotate-90",
              )}
            />
            {t("ai.customSettings")}
          </button>
          {customOpen ? (
            <div className="space-y-2.5 border-t border-line/60 px-3 py-2.5">
              {kind === "llm" ? protocolSelect : null}
              <div>
                <Label>{t("ai.baseUrl")}</Label>
                <Input
                  aria-label={t("ai.baseUrl")}
                  value={draft.baseUrl}
                  onChange={(event) => onChange({ ...draft, baseUrl: event.target.value })}
                  placeholder={preset?.base_url || t("ai.basePlaceholder")}
                  className="h-9 font-mono text-[13px]"
                  spellCheck={false}
                />
                <p className="mt-1 text-[12px] leading-relaxed text-slate-500">
                  {t("ai.baseUrlHint")}
                </p>
              </div>
              {children}
            </div>
          ) : null}
        </div>

        {/* 按角色模型路由（仅 LLM 角色，预设与自定义模式共用） */}
        {kind === "llm" ? (
          <div className="rounded-lg border border-line/70">
            <button
              type="button"
              onClick={() => setRoleModelsOpen((value) => !value)}
              aria-expanded={roleModelsOpen}
              className="flex w-full items-center gap-1 px-3 py-2 text-left text-[13px] text-slate-300 transition hover:text-slate-100"
            >
              <ChevronDown
                className={cn(
                  "h-3 w-3 shrink-0 text-slate-500 transition",
                  roleModelsOpen ? "rotate-0" : "-rotate-90",
                )}
              />
              <span>{t("ai.roleModelsTitle")}</span>
            </button>
            {roleModelsOpen ? (
              <div className="space-y-2.5 border-t border-line/60 px-3 py-2.5">
                <p className="text-[12px] leading-relaxed text-slate-500">
                  {t("ai.roleModelsHint")}
                </p>
                {ROLE_MODEL_FIELDS.map((field) => (
                  <div key={field.key}>
                    <Label>{t(field.labelKey)}</Label>
                    <Input
                      aria-label={t(field.labelKey)}
                      data-testid={`role-model-${field.key}`}
                      value={draft.roleModels[field.key]}
                      onChange={(event) =>
                        onChange({
                          ...draft,
                          roleModels: {
                            ...draft.roleModels,
                            [field.key]: event.target.value,
                          },
                        })
                      }
                      placeholder={t("ai.roleModelPlaceholder")}
                      className="h-9 font-mono text-[13px]"
                      spellCheck={false}
                    />
                  </div>
                ))}
              </div>
            ) : null}
          </div>
        ) : null}

        {isCustom ? (
          <p className="text-[12px] leading-relaxed text-slate-500">{t("ai.customHint")}</p>
        ) : null}
        {extra}

        <div className="flex flex-wrap items-center gap-2 pt-1">
          <Button
            size="sm"
            variant="secondary"
            className="text-[13px]"
            onClick={onTest}
            loading={testing}
          >
            <Sparkles className="h-3 w-3" />
            {testing ? t("ai.testing") : t("ai.test")}
          </Button>
          {result ? (
            <span
              className={cn(
                "inline-flex min-w-0 items-center gap-1 truncate font-mono text-[12px]",
                result.ok ? "text-mint" : "text-rose",
              )}
              title={result.detail}
            >
              {result.ok ? <Check className="h-3 w-3" /> : <X className="h-3 w-3" />}
              {result.ok
                ? t("ai.testOk", { ms: result.latency_ms, detail: result.detail })
                : `${t("ai.testFailed")} · ${result.detail}`}
            </span>
          ) : null}
          {actions ? <span className="ml-auto flex items-center gap-2">{actions}</span> : null}
        </div>
      </div>
    </div>
  );
}
