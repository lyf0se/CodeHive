import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowLeft,
  Brain,
  Check,
  ChevronDown,
  Cpu,
  Database,
  ExternalLink,
  Eye,
  EyeOff,
  KeyRound,
  Layers,
  Plus,
  RefreshCw,
  Search,
  SlidersHorizontal,
  Sparkles,
  Wifi,
  X,
} from "lucide-react";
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
import { OAuthLoginSection } from "./OAuthLoginSection";

type Kind = "llm" | "embedding";
type LlmView = "list" | "editor";

const REASONING_MODEL_RE =
  /(reasoner|deepseek-r1|\bo1\b|\bo3\b|\bo4\b|qwq|qwen3|claude-(?:3-7|3\.7|4|sonnet-4|opus-4|haiku-4)|gemini-2\.5|thinking|spark-x|kimi-k2|glm-(?:4\.7|5)|mimo-v2|ring-2)/i;

function isReasoningModelId(modelId: string): boolean {
  return REASONING_MODEL_RE.test(modelId.trim());
}

const ORDERED_THINKING_LEVELS: ThinkingLevel[] = [
  "off",
  "minimal",
  "low",
  "medium",
  "high",
  "xhigh",
  "max",
];

function normalizeThinkingLevel(value?: string | null): ThinkingLevel {
  const cleaned = (value ?? "").trim().toLowerCase();
  if (cleaned === "none") return "off";
  if (ORDERED_THINKING_LEVELS.includes(cleaned as ThinkingLevel)) {
    return cleaned as ThinkingLevel;
  }
  return "off";
}

function buildThinkingLevelsFromRaw(rawLevels?: string[] | null): ThinkingLevel[] | null {
  if (!rawLevels || rawLevels.length === 0) return null;
  const set = new Set(rawLevels.map((item) => normalizeThinkingLevel(item)));
  const ordered = ORDERED_THINKING_LEVELS.filter((lvl) => set.has(lvl));
  return ordered.length > 0 ? ordered : null;
}

function thinkingLabelKey(level: ThinkingLevel): string {
  switch (level) {
    case "minimal":
      return "ai.thinkingMinimal";
    case "low":
      return "ai.thinkingLow";
    case "medium":
      return "ai.thinkingMedium";
    case "high":
      return "ai.thinkingHigh";
    case "xhigh":
      return "ai.thinkingXhigh";
    case "max":
      return "ai.thinkingMax";
    default:
      return "ai.thinkingOff";
  }
}

/** 为供应商卡片生成一致的首字母色标样式。 */
function providerAvatarTone(id: string): string {
  const key = id.toLowerCase();
  if (key.includes("deepseek") || key.includes("openai") || key.includes("azure")) {
    return "border-accent/30 bg-accent/12 text-accent-soft";
  }
  if (key.includes("anthropic") || key.includes("claude")) {
    return "border-amber/30 bg-amber/12 text-amber";
  }
  if (key.includes("gemini") || key.includes("google") || key.includes("qwen")) {
    return "border-violet/30 bg-violet/12 text-violet";
  }
  if (key.includes("ollama") || key.includes("local") || key.includes("vllm")) {
    return "border-mint/30 bg-mint/12 text-mint";
  }
  return "border-line-strong bg-[var(--surface-hover)] text-slate-300";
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
  /** 显式自定义供应商编辑模式（防止输入途中命中预设 ID 卸载表单） */
  customMode?: boolean;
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
  /** wire 协议：openai | responses | anthropic 等（仅 LLM 角色使用）。 */
  protocol: string;
  /** 鉴权方式：api_key | oauth | none（仅 LLM 角色使用）。 */
  authType: LLMAuthType;
  /** 默认思考强度（仅 LLM 角色使用）。 */
  thinkingLevel: ThinkingLevel;
  /** 是否在本次编辑中主动修改过思考强度。 */
  thinkingLevelDirty?: boolean;
  /** 按角色覆写的模型路由（仅 LLM 角色使用）。 */
  roleModels: RoleModelsDraft;
  /** 按思考档位覆写的推理 token 预算（仅 LLM 角色使用）。 */
  thinkingBudgets: Record<string, string>;
  /** 是否在本次编辑中主动修改过思考预算。 */
  thinkingBudgetsDirty?: boolean;
}

const THINKING_BUDGET_LEVELS: ThinkingLevel[] = [
  "minimal",
  "low",
  "medium",
  "high",
  "xhigh",
  "max",
];

function thinkingBudgetsFrom(raw?: Record<string, number>): Record<string, string> {
  const out: Record<string, string> = {};
  if (!raw) return out;
  for (const lvl of THINKING_BUDGET_LEVELS) {
    const val = raw[lvl];
    if (typeof val === "number" && Number.isFinite(val) && val > 0) {
      out[lvl] = String(Math.round(val));
    }
  }
  return out;
}

function toThinkingBudgetsPayload(
  draft?: Record<string, string>,
): Record<string, number> {
  const payload: Record<string, number> = {};
  if (!draft) return payload;
  for (const lvl of THINKING_BUDGET_LEVELS) {
    const parsed = Number((draft[lvl] ?? "").trim());
    if (Number.isFinite(parsed) && parsed > 0) {
      payload[lvl] = Math.round(parsed);
    }
  }
  return payload;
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
  const preset = config.catalog.llm.find((item) => item.id === profile.provider);
  return {
    profileId: profile.id,
    profileName: profile.name,
    isNewProfile: false,
    customMode: !preset || Boolean(preset.custom),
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
    thinkingBudgets: thinkingBudgetsFrom(config.llm.thinking_budgets),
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
      customMode: !preset || Boolean(preset.custom),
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
      thinkingBudgets: thinkingBudgetsFrom(config.llm.thinking_budgets),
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
    thinkingBudgets: {},
  };
}

function providerOf(config: AIConfig, kind: Kind, id: string): AIProvider | undefined {
  return config.catalog[kind].find((item) => item.id === id);
}

/** 字典文案优先；缺失时回退到后端目录原文。 */
function localize(t: (key: string) => string, key: string, fallback: string): string {
  const value = t(key);
  return value === key ? fallback : value;
}

/** 统一的密钥输入与明文/掩码切换组件，避免各鉴权表单重复代码。 */
function SecretInput({
  label,
  hint,
  value,
  placeholder,
  showSecret,
  onToggleShow,
  showAriaLabel,
  onChange,
}: {
  label: string;
  hint?: string;
  value: string;
  placeholder: string;
  showSecret: boolean;
  onToggleShow: () => void;
  showAriaLabel: string;
  onChange: (value: string) => void;
}) {
  return (
    <div>
      <Label hint={hint}>{label}</Label>
      <div className="relative">
        <Input
          type={showSecret ? "text" : "password"}
          aria-label={label}
          value={value}
          onChange={(event) => onChange(event.target.value)}
          placeholder={placeholder}
          className="h-9 pr-9 font-mono text-ui"
          autoComplete="off"
          spellCheck={false}
        />
        <button
          type="button"
          onClick={onToggleShow}
          aria-label={showAriaLabel}
          className="absolute right-2.5 top-1/2 -translate-y-1/2 cursor-pointer text-slate-500 transition-colors hover:text-slate-200"
        >
          {showSecret ? <EyeOff className="h-3.5 w-3.5" /> : <Eye className="h-3.5 w-3.5" />}
        </button>
      </div>
    </div>
  );
}

/**
 * AI 模型与服务配置工作台：
 * 顶部以 1 行精简分段切换「对话模型 / 向量模型」并携带上下文动作，
 * 「对话模型」采用全宽主从式（方案总览列表 ↔ 全宽编辑视图 + 吸底保存栏），
 * 消除旧版双窄栏挤压与嵌套卡片，并去除网页抓取设置页（后端已免费直连可用）。
 */
export function AiSettingsPanel({ workspaceId }: { workspaceId?: string }) {
  const closeSettings = useSettingsStore((state) => state.closeSettings);
  const { t, locale } = useI18n();
  const queryClient = useQueryClient();
  const [llm, setLlm] = useState<Draft | null>(null);
  const [embedding, setEmbedding] = useState<Draft | null>(null);
  const [embeddingDirty, setEmbeddingDirty] = useState(false);
  const [results, setResults] = useState<Partial<Record<Kind, AITestResult>>>({});
  const [role, setRole] = useState<Kind>("llm");
  const [llmView, setLlmView] = useState<LlmView>("list");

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
      const llmPreset = config.data ? providerOf(config.data, "llm", llm.provider) : undefined;
      const isCustomLlm = Boolean(llm.customMode) || !llmPreset || Boolean(llmPreset.custom);
      const shouldSendProfileMeta =
        llm.isNewProfile || isCustomLlm || (config.data?.llm_profiles?.length ?? 0) > 0;
      if (llm.profileId && shouldSendProfileMeta) {
        llmPayload.profile_id = llm.profileId;
      }
      if (llm.profileName?.trim() && shouldSendProfileMeta) {
        llmPayload.profile_name = llm.profileName.trim();
      }
      if (llm.models && llm.models.length > 0 && shouldSendProfileMeta) {
        llmPayload.models = dedupeModels(llm.model, llm.models);
      }
      if (llm.thinkingLevelDirty || (llm.thinkingLevel && llm.thinkingLevel !== "off")) {
        llmPayload.thinking_level = llm.thinkingLevel;
      }
      const budgetsPayload = toThinkingBudgetsPayload(llm.thinkingBudgets);
      if (llm.thinkingBudgetsDirty || Object.keys(budgetsPayload).length > 0) {
        llmPayload.thinking_budgets = budgetsPayload;
      }
      return api.updateAIConfig({
        llm: llmPayload as unknown as AIConfig["llm"],
        embedding: {
          provider: embedding.provider,
          base_url: embedding.baseUrl,
          model: embedding.model,
          api_key: embedding.apiKey ? embedding.apiKey : undefined,
        },
      });
    },
    onSuccess: (data) => {
      setLlm(draftFrom(data, "llm"));
      setEmbedding(draftFrom(data, "embedding"));
      queryClient.setQueryData(["ai-config"], data);
      queryClient.invalidateQueries({ queryKey: ["ai-registry"] });
      queryClient.invalidateQueries({ queryKey: ["health"] });
      if (role === "llm" && data.llm_profiles && data.llm_profiles.length > 0) {
        setLlmView("list");
      }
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
    mutationFn: (kind: Kind) => {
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
                profile_id: draft.profileId,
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
      <section className="panel space-y-3 p-5">
        <div className="skeleton h-9 w-64 rounded-lg" />
        <div className="skeleton h-24 rounded-xl" />
        <div className="skeleton h-56 rounded-xl" />
      </section>
    );
  }

  const hasSavedProfiles = (catalog.llm_profiles?.length ?? 0) > 0;
  const effectiveLlmView: LlmView = hasSavedProfiles ? llmView : "editor";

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
      const nextSupportsThinking = isReasoningModelId(nextModel);
      const nextThinking: ThinkingLevel =
        providerId !== previous.provider || !nextSupportsThinking
          ? "off"
          : previous.thinkingLevel;
      const nextName = localize(t, `prov.${providerId}.label`, preset?.label ?? providerId);
      setLlm({
        ...previous,
        profileId: previous.isNewProfile ? previous.profileId : providerId,
        profileName: nextName,
        customMode: !preset || Boolean(preset.custom),
        savedKeySet: false,
        savedKeyHint: null,
        provider: providerId,
        baseUrl: preset?.base_url ?? "",
        model: nextModel,
        models: nextModels,
        apiKey: previous.apiKey,
        protocol: preset?.protocol || "openai",
        authType: nextAuthType,
        thinkingLevel: nextThinking,
        thinkingLevelDirty:
          nextThinking !== previous.thinkingLevel ? true : previous.thinkingLevelDirty,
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
      thinkingBudgets: {},
    };
    setEmbedding(update);
    setEmbeddingDirty(true);
    setResults((prev) => ({ ...prev, [kind]: undefined }));
  };

  const handleStartAddPlan = () => {
    setRole("llm");
    setLlmView("editor");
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
      customMode: !candidatePreset || Boolean(candidatePreset.custom),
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
      thinkingBudgets: llm.thinkingBudgets,
    });
    setResults((prev) => ({ ...prev, llm: undefined }));
  };

  const handleStartImportEnvGroup = (group: RegisteredProviderGroupView) => {
    setRole("llm");
    setLlmView("editor");
    const firstModel = group.models[0]?.model_id ?? "";
    const modelIds = dedupeModels(
      firstModel,
      group.models.map((item) => item.model_id),
    );
    setLlm({
      profileId: `plan-${group.provider}-${Date.now().toString(36).slice(-4)}`,
      profileName: group.name,
      isNewProfile: true,
      customMode:
        !providerOf(catalog, "llm", group.provider) ||
        Boolean(providerOf(catalog, "llm", group.provider)?.custom),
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
      thinkingBudgets: llm.thinkingBudgets,
    });
    setResults((prev) => ({ ...prev, llm: undefined }));
  };

  const handleBackToList = () => {
    setLlm(draftFrom(catalog, "llm"));
    setResults((prev) => ({ ...prev, llm: undefined }));
    setLlmView("list");
  };

  const llmPreset = providerOf(catalog, "llm", llm.provider);
  const envGroups = (registryQuery.data?.groups ?? []).filter((g) => g.source === "env");
  const backLabel = locale === "en" ? "Back to plans" : "返回方案列表";

  const tabs: {
    kind: Kind;
    label: string;
    detail: string;
    ok: boolean;
    icon: typeof Cpu;
  }[] = [
    {
      kind: "llm",
      label: t("ai.llm"),
      detail: llm.model || "—",
      ok: Boolean(catalog.llm.configured),
      icon: Cpu,
    },
    {
      kind: "embedding",
      label: t("ai.embedding"),
      detail: embedding.model || "—",
      ok: Boolean(catalog.embedding.configured),
      icon: Database,
    },
  ];

  const renderActionBar = (kind: Kind) => {
    const result = results[kind];
    const testing = test.isPending && test.variables === kind;
    const onCancel = kind === "llm" && hasSavedProfiles ? handleBackToList : () => closeSettings();
    return (
      <div className="mt-3 flex shrink-0 flex-wrap items-center gap-2 border-t border-line pt-3">
        <Button
          size="sm"
          variant="secondary"
          className="text-ui"
          onClick={() => test.mutate(kind)}
          loading={testing}
        >
          <Wifi className="h-3.5 w-3.5" />
          {testing ? t("ai.testing") : t("ai.test")}
        </Button>
        {result ? (
          <span
            className={cn(
              "inline-flex min-w-0 max-w-full items-center gap-1.5 truncate rounded-md border px-2.5 py-1 font-mono text-meta",
              result.ok
                ? "border-mint/30 bg-mint/10 text-mint"
                : "border-rose/30 bg-rose/10 text-rose",
            )}
            title={result.detail}
          >
            {result.ok ? (
              <Check className="h-3 w-3 shrink-0" />
            ) : (
              <X className="h-3 w-3 shrink-0" />
            )}
            <span className="truncate">
              {result.ok
                ? t("ai.testOk", { ms: result.latency_ms, detail: result.detail })
                : `${t("ai.testFailed")} · ${result.detail}`}
            </span>
          </span>
        ) : null}
        <span className="ml-auto flex items-center gap-2">
          <Button variant="secondary" size="sm" className="text-ui" onClick={onCancel}>
            {t("common.cancel")}
          </Button>
          <Button
            variant="primary"
            size="sm"
            className="text-ui"
            onClick={() => save.mutate()}
            loading={save.isPending}
          >
            <Check className="h-3.5 w-3.5" />
            {t("ai.save")}
          </Button>
        </span>
      </div>
    );
  };

  return (
    <div className="flex h-full min-h-0 flex-col gap-3.5">
      {/* 顶部单行分段导航 + 上下文操作区（释放完整主空间给配置内容） */}
      <header className="flex shrink-0 flex-wrap items-center justify-between gap-2.5 border-b border-line pb-3">
        <div className="inline-flex flex-wrap items-center gap-1 rounded-xl border border-line bg-[var(--surface-sunken)] p-1">
          {tabs.map((item) => {
            const active = role === item.kind;
            const Icon = item.icon;
            return (
              <button
                key={item.kind}
                type="button"
                onClick={() => setRole(item.kind)}
                aria-label={item.label}
                aria-pressed={active}
                className={cn(
                  "flex cursor-pointer items-center gap-2 rounded-lg px-3 py-1.5 text-left transition-colors duration-150",
                  active
                    ? "bg-[var(--surface-raised)] text-slate-100 shadow-xs"
                    : "text-slate-400 hover:bg-[var(--surface-hover)] hover:text-slate-200",
                )}
              >
                <Icon className={cn("h-3.5 w-3.5 shrink-0", active ? "text-accent" : "text-slate-500")} />
                <span className="text-ui font-medium">{item.label}</span>
                <span
                  className={cn(
                    "hidden max-w-[160px] truncate rounded border border-line/70 bg-[var(--surface-sunken)] px-1.5 py-0.5 font-mono text-micro sm:inline-block",
                    active ? "text-slate-300" : "text-slate-500",
                  )}
                >
                  {item.detail}
                </span>
                <span
                  className={cn(
                    "h-1.5 w-1.5 shrink-0 rounded-full",
                    item.ok ? "bg-mint" : "bg-amber",
                  )}
                  title={item.ok ? t("common.configured") : t("common.notConfigured")}
                />
              </button>
            );
          })}
        </div>

        <div className="flex items-center gap-2">
          {role === "llm" ? (
            effectiveLlmView === "list" ? (
              <Button
                variant="primary"
                size="sm"
                className="h-8 px-3 text-meta"
                data-testid="add-llm-plan-btn"
                onClick={handleStartAddPlan}
              >
                <Plus className="h-3.5 w-3.5" />
                {t("ai.addPlan")}
              </Button>
            ) : hasSavedProfiles ? (
              <Button
                variant="secondary"
                size="sm"
                className="h-8 px-3 text-meta"
                data-testid="llm-back-to-list-btn"
                onClick={handleBackToList}
              >
                <ArrowLeft className="h-3.5 w-3.5" />
                {backLabel}
              </Button>
            ) : null
          ) : (
            <span className="inline-flex items-center gap-1.5 rounded-lg border border-line bg-[var(--surface-sunken)] px-2.5 py-1 font-mono text-micro text-slate-400">
              <Database className="h-3 w-3 text-accent" />
              {t("ai.dims", { dim: catalog.embedding.dim })}
            </span>
          )}
        </div>
      </header>

      {/* 主工作区 */}
      <div data-testid="ai-role-workspace" className="min-h-0 flex-1">
        {role === "llm" ? (
          effectiveLlmView === "list" ? (
            <LlmPlanListView
              catalog={catalog}
              envGroups={envGroups}
              hiddenPickerSet={hiddenPickerSet}
              registryGroups={registryQuery.data?.groups}
              switching={switchPlan.isPending}
              deleting={deletePlan.isPending}
              togglingPicker={togglePickerVisibility.isPending}
              onUsePlan={(prof) => switchPlan.mutate(prof)}
              onEditPlan={(prof) => {
                setLlm(draftFromProfile(catalog, prof));
                setResults((prev) => ({ ...prev, llm: undefined }));
                setLlmView("editor");
              }}
              onDeletePlan={(profileId) => deletePlan.mutate(profileId)}
              onTogglePicker={(body) => togglePickerVisibility.mutate(body)}
              onImportEnvGroup={handleStartImportEnvGroup}
            />
          ) : (
            <div data-testid="llm-editor-view" className="flex h-full min-h-0 flex-col">
              <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain pr-1">
                <ProviderCard
                  kind="llm"
                  title={t("ai.llm")}
                  draft={llm}
                  preset={llmPreset}
                  providers={catalog.catalog.llm}
                  onChange={setLlm}
                  onProvider={(id) => applyProvider("llm", id)}
                  registryGroups={registryQuery.data?.groups}
                  keySet={
                    llm.isNewProfile
                      ? false
                      : (llm.savedKeySet ?? catalog.llm.api_key_set)
                  }
                  keyHint={
                    llm.isNewProfile
                      ? null
                      : (llm.savedKeyHint !== undefined
                          ? llm.savedKeyHint
                          : catalog.llm.api_key_hint)
                  }
                >
                  {llmPreset ? (
                    <ModelDirectorySection
                      embedded
                      provider={llmPreset}
                      baseUrl={llm.baseUrl}
                      apiKey={llm.apiKey}
                      profileId={llm.profileId}
                      protocol={llm.protocol}
                      authType={llm.authType}
                      activeModel={llm.model}
                      onPickActive={(modelId) =>
                        setLlm({
                          ...llm,
                          model: modelId,
                          models: dedupeModels(modelId, llm.models),
                          ...(isReasoningModelId(modelId)
                            ? {}
                            : { thinkingLevel: "off" as ThinkingLevel, thinkingLevelDirty: true }),
                        })
                      }
                    />
                  ) : null}
                </ProviderCard>
              </div>
              {renderActionBar("llm")}
            </div>
          )
        ) : (
          <div className="flex h-full min-h-0 flex-col">
            <div className="min-h-0 flex-1 space-y-4 overflow-y-auto overscroll-contain pr-1">
              <ProviderCard
                kind="embedding"
                title={t("ai.embedding")}
                draft={embedding}
                preset={providerOf(catalog, "embedding", embedding.provider)}
                providers={catalog.catalog.embedding}
                onChange={(value) => {
                  setEmbedding(value);
                  setEmbeddingDirty(true);
                }}
                onProvider={(id) => applyProvider("embedding", id)}
                keySet={catalog.embedding.api_key_set}
                keyHint={catalog.embedding.api_key_hint}
                extra={
                  <div className="flex items-center gap-2 rounded-lg border border-line bg-[var(--surface-sunken)] px-3 py-2 text-meta text-slate-400">
                    <Database className="h-3.5 w-3.5 shrink-0 text-accent" />
                    <span className="font-mono text-slate-200">
                      {t("ai.dims", { dim: catalog.embedding.dim })}
                    </span>
                  </div>
                }
              />
            </div>

            {embeddingDirty && workspaceId ? (
              <div className="panel mt-3 flex shrink-0 items-center justify-between gap-3 px-4 py-2.5">
                <span className="text-meta text-slate-300">
                  向量引擎已更改，建议重建代码索引以保持检索一致
                </span>
                <Button
                  variant="secondary"
                  size="sm"
                  onClick={() => reindex.mutate()}
                  loading={reindex.isPending}
                >
                  <RefreshCw className="h-3.5 w-3.5" />
                  {t("ai.reindex")}
                </Button>
              </div>
            ) : null}

            {renderActionBar("embedding")}
          </div>
        )}
      </div>
    </div>
  );
}

/** 对话模型方案总览视图：全宽卡片式展示已配置方案与环境变量自动发现。 */
function LlmPlanListView({
  catalog,
  envGroups,
  hiddenPickerSet,
  registryGroups,
  switching,
  deleting,
  togglingPicker,
  onUsePlan,
  onEditPlan,
  onDeletePlan,
  onTogglePicker,
  onImportEnvGroup,
}: {
  catalog: AIConfig;
  envGroups: RegisteredProviderGroupView[];
  hiddenPickerSet: Set<string>;
  registryGroups?: RegisteredProviderGroupView[];
  switching: boolean;
  deleting: boolean;
  togglingPicker: boolean;
  onUsePlan: (prof: LLMProfileView) => void;
  onEditPlan: (prof: LLMProfileView) => void;
  onDeletePlan: (profileId: string) => void;
  onTogglePicker: (body: { profile_id: string; model_id?: string | null; visible: boolean }) => void;
  onImportEnvGroup: (group: RegisteredProviderGroupView) => void;
}) {
  const { t, locale } = useI18n();
  const profiles = catalog.llm_profiles ?? [];

  return (
    <div
      data-testid="llm-plan-list"
      className="h-full space-y-5 overflow-y-auto overscroll-contain pb-4 pr-1"
    >
      <section className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <span className="text-ui font-semibold text-slate-100">{t("ai.plansTitle")}</span>
            <span className="rounded-md border border-line bg-[var(--surface-sunken)] px-2 py-0.5 font-mono text-micro text-slate-400">
              {t("ai.planCount", { count: profiles.length })}
            </span>
          </div>
          <span className="text-micro text-slate-500">
            {locale === "en"
              ? "Click a model pill to switch active model; click the eye icon to toggle chat picker visibility."
              : "点击模型即可切换当前对话默认模型；点击右侧眼睛可控制是否在聊天选择框显示"}
          </span>
        </div>

        <div className="space-y-2.5">
          {profiles.map((prof) => {
            const profModels =
              prof.models && prof.models.length > 0 ? prof.models : [prof.model];
            const profThinking = normalizeThinkingLevel(prof.thinking_level);
            const preset = catalog.catalog.llm.find((item) => item.id === prof.provider);
            const providerLabel = localize(
              t,
              `prov.${prof.provider}.label`,
              preset?.label ?? prof.provider,
            );
            return (
              <div
                key={prof.id}
                data-testid={`llm-plan-row-${prof.id}`}
                className={cn(
                  "rounded-xl border px-4 py-3.5 transition-colors",
                  prof.active
                    ? "border-accent/45 bg-accent/[0.04]"
                    : "border-line bg-[var(--surface-sunken)] hover:border-line-strong",
                )}
              >
                {/* 顶行：方案状态、标题、元信息与操作按钮 */}
                <div className="flex flex-wrap items-center justify-between gap-2.5">
                  <div className="flex min-w-0 flex-wrap items-center gap-2">
                    <span
                      className={cn(
                        "h-2 w-2 shrink-0 rounded-full",
                        prof.configured ? "bg-mint" : "bg-amber",
                      )}
                      title={prof.configured ? t("common.configured") : t("common.notConfigured")}
                    />
                    <span className="text-[14px] font-semibold text-slate-100">{prof.name}</span>
                    {prof.active ? (
                      <span className="rounded-md border border-accent/35 bg-accent/15 px-2 py-0.5 font-mono text-micro font-medium text-accent-soft">
                        {t("ai.planActive")}
                      </span>
                    ) : null}
                    <span className="rounded border border-line bg-[var(--surface-raised)] px-1.5 py-0.5 font-mono text-micro text-slate-400">
                      {providerLabel}
                    </span>
                    <span className="rounded border border-line bg-[var(--surface-raised)] px-1.5 py-0.5 font-mono text-micro text-slate-400">
                      {prof.protocol || "openai"}
                    </span>
                    {profThinking !== "off" ? (
                      <span className="inline-flex items-center gap-1 rounded border border-line bg-[var(--surface-raised)] px-1.5 py-0.5 font-mono text-micro text-slate-300">
                        <Brain className="h-3 w-3 text-accent" />
                        {t(thinkingLabelKey(profThinking))}
                      </span>
                    ) : null}
                    {prof.api_key_hint ? (
                      <span className="font-mono text-micro text-slate-500">
                        {prof.api_key_hint}
                      </span>
                    ) : null}
                  </div>

                  <div className="flex shrink-0 items-center gap-1.5">
                    {!prof.active ? (
                      <button
                        type="button"
                        data-testid={`use-plan-${prof.id}`}
                        onClick={() => onUsePlan(prof)}
                        disabled={switching}
                        className="cursor-pointer rounded-lg border border-accent/40 bg-accent/10 px-2.5 py-1 text-meta font-medium text-accent transition-colors hover:bg-accent/20 disabled:opacity-50"
                      >
                        {t("ai.planUse")}
                      </button>
                    ) : null}
                    <button
                      type="button"
                      data-testid={`edit-plan-${prof.id}`}
                      onClick={() => onEditPlan(prof)}
                      className="cursor-pointer rounded-lg border border-line bg-[var(--surface-raised)] px-2.5 py-1 text-meta text-slate-200 transition-colors hover:border-line-strong hover:bg-[var(--surface-hover)]"
                    >
                      {t("common.edit")}
                    </button>
                    {profiles.length > 1 && !prof.active ? (
                      <button
                        type="button"
                        data-testid={`delete-plan-${prof.id}`}
                        onClick={() => onDeletePlan(prof.id)}
                        disabled={deleting}
                        className="cursor-pointer rounded-lg px-2.5 py-1 text-meta text-rose/85 transition-colors hover:bg-rose/10 hover:text-rose disabled:opacity-50"
                      >
                        {t("common.delete")}
                      </button>
                    ) : null}
                  </div>
                </div>

                {/* 下行：全宽展示完整模型列表，不再强行截断 */}
                <div className="mt-3 flex flex-wrap items-center gap-2 border-t border-line/60 pt-2.5">
                  {profModels.map((mId) => {
                    const regGroup = registryGroups?.find((g) => g.profile_id === prof.id);
                    const regModel = regGroup?.models.find((m) => m.model_id === mId);
                    const isHidden =
                      regModel?.visible_in_picker === false ||
                      hiddenPickerSet.has(`${prof.id}::${mId}`) ||
                      hiddenPickerSet.has(`${prof.id}::*`);
                    const modelIsReasoning =
                      regModel?.is_reasoning ?? isReasoningModelId(mId);
                    const isCurrentPrimary = prof.active && mId === catalog.llm.model;
                    return (
                      <span
                        key={mId}
                        className={cn(
                          "inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 font-mono text-meta transition-colors",
                          isHidden && "opacity-55",
                          isCurrentPrimary
                            ? "border-accent/50 bg-accent/15 font-medium text-accent-soft"
                            : "border-line bg-[var(--surface-raised)] text-slate-300 hover:border-line-strong",
                        )}
                      >
                        <button
                          type="button"
                          onClick={() => onUsePlan({ ...prof, model: mId })}
                          disabled={switching || isCurrentPrimary}
                          title={isCurrentPrimary ? t("ai.planActive") : t("ai.dirUseAsChat")}
                          className={cn(
                            "inline-flex items-center gap-1.5 text-left",
                            isCurrentPrimary ? "cursor-default" : "cursor-pointer",
                          )}
                        >
                          <span className={cn(isHidden && "line-through")}>{mId}</span>
                          {modelIsReasoning ? (
                            <Brain className="h-3 w-3 shrink-0 text-accent/80" />
                          ) : null}
                          {isCurrentPrimary ? <Check className="h-3 w-3 shrink-0 text-accent" /> : null}
                        </button>
                        <button
                          type="button"
                          data-testid={`toggle-model-visible-${prof.id}-${mId}`}
                          disabled={togglingPicker}
                          onClick={() =>
                            onTogglePicker({
                              profile_id: prof.id,
                              model_id: mId,
                              visible: isHidden,
                            })
                          }
                          title={
                            isHidden ? t("ai.modelHiddenInChat") : t("ai.modelVisibleInChat")
                          }
                          className={cn(
                            "cursor-pointer rounded p-0.5 transition-colors hover:text-accent disabled:opacity-50",
                            isHidden ? "text-amber" : "text-slate-500",
                          )}
                        >
                          {isHidden ? (
                            <EyeOff className="h-3 w-3" />
                          ) : (
                            <Eye className="h-3 w-3" />
                          )}
                        </button>
                      </span>
                    );
                  })}
                </div>
              </div>
            );
          })}
        </div>
      </section>

      {envGroups.length > 0 ? (
        <section
          data-testid="env-discovered-providers"
          className="space-y-2.5 border-t border-line/70 pt-4"
        >
          <div className="mono-label text-micro">{t("ai.envDiscoveredTitle")}</div>
          <div className="space-y-2">
            {envGroups.map((group) => {
              const groupHidden =
                Boolean(group.hidden_in_picker) ||
                hiddenPickerSet.has(`${group.profile_id}::*`);
              return (
                <div
                  key={group.profile_id}
                  className={cn(
                    "flex flex-wrap items-center justify-between gap-3 rounded-xl border border-dashed border-mint/35 bg-mint/[0.03] px-4 py-2.5",
                    groupHidden && "opacity-60",
                  )}
                >
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="h-2 w-2 shrink-0 rounded-full bg-mint" />
                      <span className="text-ui font-medium text-slate-200">{group.name}</span>
                      <span className="rounded border border-mint/30 bg-mint/10 px-1.5 py-0.5 font-mono text-micro text-mint">
                        {t("ai.envSourceBadge")}
                      </span>
                      <span className="truncate font-mono text-micro text-slate-400">
                        {group.models.map((m) => m.model_id).slice(0, 4).join(" · ")}
                      </span>
                    </div>
                  </div>
                  <div className="flex shrink-0 items-center gap-1.5">
                    <button
                      type="button"
                      data-testid={`toggle-env-visible-${group.profile_id}`}
                      disabled={togglingPicker}
                      onClick={() =>
                        onTogglePicker({
                          profile_id: group.profile_id,
                          model_id: null,
                          visible: groupHidden,
                        })
                      }
                      title={t("ai.envToggleVisible")}
                      className={cn(
                        "cursor-pointer rounded-lg border p-1.5 transition-colors disabled:opacity-50",
                        groupHidden
                          ? "border-amber/30 bg-amber/10 text-amber hover:border-accent/40 hover:text-accent"
                          : "border-line bg-[var(--surface-raised)] text-slate-300 hover:border-accent/40 hover:text-accent",
                      )}
                    >
                      {groupHidden ? (
                        <EyeOff className="h-3.5 w-3.5" />
                      ) : (
                        <Eye className="h-3.5 w-3.5" />
                      )}
                    </button>
                    <button
                      type="button"
                      onClick={() => onImportEnvGroup(group)}
                      className="cursor-pointer rounded-lg border border-line bg-[var(--surface-raised)] px-3 py-1 text-meta font-medium text-slate-200 transition-colors hover:border-accent/40 hover:text-accent"
                    >
                      {t("ai.envImportPlan")}
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        </section>
      ) : null}
    </div>
  );
}

/** 供应商配置表单（扁平全宽分区：供应商/端点、模型矩阵、鉴权、高级参数）。 */
function ProviderCard({
  kind,
  title,
  draft,
  preset,
  providers,
  onChange,
  onProvider,
  keySet,
  keyHint,
  extra,
  children,
  registryGroups,
}: {
  kind: Kind;
  title: string;
  draft: Draft;
  preset?: AIProvider;
  providers: AIProvider[];
  onChange: (draft: Draft) => void;
  onProvider: (id: string) => void;
  keySet: boolean;
  keyHint: string | null;
  extra?: React.ReactNode;
  children?: React.ReactNode;
  registryGroups?: RegisteredProviderGroupView[];
}) {
  const { t } = useI18n();
  const qc = useQueryClient();
  const isCustom = Boolean(draft.customMode) || !preset || Boolean(preset.custom);
  const showKey = isCustom ? true : (preset?.requires_key ?? true);

  const [customOpen, setCustomOpen] = useState(false);
  const [roleModelsOpen, setRoleModelsOpen] = useState(() =>
    kind === "llm" && hasAnyRoleModel(draft.roleModels),
  );
  const [newModelInput, setNewModelInput] = useState("");
  const [showSecret, setShowSecret] = useState(false);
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
    setShowSecret(false);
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
    const nextIsReasoning =
      liveModels.find((m) => m.model_id === nextPrimary)?.is_reasoning ??
      isReasoningModelId(nextPrimary);
    onChange({
      ...draft,
      model: nextPrimary,
      models: remaining,
      ...(nextPrimary !== draft.model && !nextIsReasoning
        ? { thinkingLevel: "off" as ThinkingLevel, thinkingLevelDirty: true }
        : {}),
    });
  };

  const envKeys = preset?.env_keys ?? [];
  const envHint = envKeys.length ? envKeys[0] : "";

  const protocolSelect = (
    <div>
      <Label>{t("ai.protocol")}</Label>
      <div className="relative">
        <select
          aria-label={t("ai.protocol")}
          data-testid="llm-protocol-select"
          value={draft.protocol}
          onChange={(event) => onChange({ ...draft, protocol: event.target.value })}
          className="h-9 w-full appearance-none rounded-lg border border-[var(--line-input)] bg-[var(--surface-input)] pl-3 pr-8 text-ui text-slate-200 outline-none transition-colors hover:border-[var(--line-input)]-strong focus:border-accent/55"
        >
          <option value="openai" className="bg-ink-850">OpenAI Chat Completions</option>
          <option value="responses" className="bg-ink-850">OpenAI Responses</option>
          <option value="anthropic" className="bg-ink-850">Anthropic Messages</option>
          <option value="gemini" className="bg-ink-850">Google Gemini (Native)</option>
          <option value="vertex" className="bg-ink-850">Google Vertex AI</option>
          <option value="bedrock" className="bg-ink-850">AWS Bedrock (Converse)</option>
          <option value="azure" className="bg-ink-850">Azure OpenAI</option>
        </select>
        <ChevronDown className="pointer-events-none absolute right-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-500" />
      </div>
      {draft.protocol === "vertex" ||
      draft.protocol === "azure" ||
      draft.protocol === "bedrock" ||
      draft.protocol === "gemini" ? (
        <p className="mt-1 text-micro leading-relaxed text-slate-400">
          {draft.protocol === "gemini" && "端点填写 Gemini Base URL（自动走 x-goog-api-key，不写入 URL）。"}
          {draft.protocol === "vertex" && "Vertex 必须填写区域端点 URL（Bearer OAuth/ADC 令牌）。"}
          {draft.protocol === "bedrock" && "Bedrock 支持 ABSK Bearer 令牌或 AK:SK[:SESSION_TOKEN]（SigV4）。"}
          {draft.protocol === "azure" && "Azure 需填写 https://<resource>.openai.azure.com 与 api-key。"}
        </p>
      ) : null}
    </div>
  );

  return (
    <div className="space-y-4">
      {/* 顶部编辑标题与预设/自定义分段开关 */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="sr-only">{title}</span>
        {kind === "llm" ? (
          <span className="inline-flex items-center gap-1.5 rounded-lg border border-accent/35 bg-accent/10 px-2.5 py-1 font-mono text-meta font-medium text-accent-soft">
            <Sparkles className="h-3 w-3" />
            {draft.isNewProfile
              ? t("ai.planNewBadge")
              : t("ai.planEditingBadge", {
                  name:
                    draft.profileName ||
                    localize(t, `prov.${draft.provider}.label`, preset?.label ?? draft.provider),
                })}
          </span>
        ) : (
          <span className="text-ui font-semibold text-slate-100">{title}</span>
        )}

        <div className="ml-auto flex items-center gap-2.5">
          {kind === "llm" ? (
            <div className="inline-flex rounded-lg border border-line bg-[var(--surface-sunken)] p-0.5">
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
                        if (custom) {
                          onProvider(custom.id);
                        } else {
                          onChange({ ...draft, customMode: true });
                        }
                        return;
                      }
                      const firstPreset = providers.find((provider) => !provider.custom);
                      if (firstPreset) {
                        onProvider(firstPreset.id);
                      } else {
                        onChange({ ...draft, customMode: false });
                      }
                    }}
                    aria-pressed={active}
                    className={cn(
                      "cursor-pointer rounded-md px-3 py-1 text-meta font-medium transition-colors",
                      active
                        ? "bg-[var(--surface-active)] text-slate-100 shadow-xs"
                        : "text-slate-500 hover:text-slate-300",
                    )}
                  >
                    {item.label}
                  </button>
                );
              })}
            </div>
          ) : null}

          {preset?.docs_url ? (
            <a
              href={preset.docs_url}
              target="_blank"
              rel="noreferrer"
              className="inline-flex items-center gap-1 rounded-lg border border-line bg-[var(--surface-sunken)] px-2.5 py-1 font-mono text-micro text-slate-400 transition-colors hover:border-accent/40 hover:text-accent-soft"
            >
              {t("ai.docs")}
              <ExternalLink className="h-3 w-3" />
            </a>
          ) : null}
        </div>
      </div>

      {/* 分区 1：自定义接入或供应商画廊（全宽下三列清爽排列） */}
      {isCustom ? (
        <div className="space-y-3 rounded-xl border border-line bg-[var(--surface-sunken)] p-4">
          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <Label>{t("ai.providerId")}</Label>
              <Input
                value={draft.provider}
                onChange={(event) =>
                  onChange({ ...draft, provider: event.target.value, customMode: true })
                }
                placeholder="acme-gateway"
                className="h-9 font-mono text-ui"
                spellCheck={false}
              />
            </div>
            <div>
              <Label>{t("ai.displayName")}</Label>
              <Input
                value={draft.profileName ?? ""}
                onChange={(event) => onChange({ ...draft, profileName: event.target.value })}
                placeholder={t("ai.displayName")}
                className="h-9 text-ui"
              />
            </div>
          </div>
          <div className="grid gap-3 sm:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
            <div>
              <Label>{t("ai.baseUrl")}</Label>
              <Input
                value={draft.baseUrl}
                onChange={(event) => onChange({ ...draft, baseUrl: event.target.value })}
                placeholder="https://gateway.example/v1"
                className="h-9 font-mono text-ui"
                spellCheck={false}
              />
            </div>
            {protocolSelect}
          </div>
          <div>
            <Label>{t("ai.model")}</Label>
            <Input
              aria-label={t("ai.model")}
              value={draft.model}
              onChange={(event) => {
                const nextModel = event.target.value;
                const nextIsReasoning =
                  liveModels.find((m) => m.model_id === nextModel)?.is_reasoning ??
                  isReasoningModelId(nextModel);
                onChange({
                  ...draft,
                  model: nextModel,
                  ...(!nextIsReasoning && draft.thinkingLevel !== "off"
                    ? { thinkingLevel: "off" as ThinkingLevel, thinkingLevelDirty: true }
                    : {}),
                });
              }}
              placeholder={t("ai.modelPlaceholder")}
              className="h-9 font-mono text-ui"
              spellCheck={false}
            />
          </div>
        </div>
      ) : null}

      <div className={cn("rounded-xl border border-line bg-[var(--surface-sunken)] p-4", isCustom && "hidden")}>
        <Label className="mb-0">{t("ai.provider")}</Label>
        {kind === "llm" ? (
          <>
            <div className="mt-2.5 flex flex-wrap items-center gap-2">
              <div
                role="group"
                aria-label={t("ai.providerGridLabel")}
                className="inline-flex flex-wrap rounded-lg border border-line bg-[var(--surface-hover)] p-0.5"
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
                      "cursor-pointer rounded-md px-2.5 py-1 text-meta font-medium transition-colors",
                      providerCategory === cat.id
                        ? "bg-[var(--surface-active)] text-slate-100"
                        : "text-slate-500 hover:text-slate-300",
                    )}
                  >
                    {cat.label}
                  </button>
                ))}
              </div>
              <div className="relative min-w-[180px] flex-1">
                <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-500" />
                <input
                  type="text"
                  data-testid="llm-provider-search"
                  value={providerQuery}
                  onChange={(event) => setProviderQuery(event.target.value)}
                  placeholder={t("ai.providerSearchPlaceholder")}
                  className="h-8 w-full rounded-lg border border-[var(--line-input)] bg-[var(--surface-input)] pl-8 pr-7 text-meta text-slate-200 placeholder:text-slate-500 outline-none transition-colors focus:border-accent/50"
                  spellCheck={false}
                />
                {providerQuery ? (
                  <button
                    type="button"
                    onClick={() => setProviderQuery("")}
                    aria-label={t("common.clear")}
                    className="absolute right-2 top-1/2 -translate-y-1/2 cursor-pointer text-slate-500 hover:text-slate-200"
                  >
                    <X className="h-3.5 w-3.5" />
                  </button>
                ) : null}
              </div>
            </div>

            <div
              role="group"
              aria-label={t("ai.providerGridLabel")}
              data-testid="llm-provider-grid"
              className="mt-2.5 grid max-h-56 grid-cols-1 gap-2 overflow-y-auto pr-0.5 sm:grid-cols-2 md:grid-cols-3"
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
                  const initial = (label.trim()[0] || provider.id[0] || "A").toUpperCase();
                  return (
                    <button
                      key={provider.id}
                      type="button"
                      data-testid={`provider-card-${provider.id}`}
                      aria-pressed={selected}
                      onClick={() => onProvider(provider.id)}
                      className={cn(
                        "flex cursor-pointer items-center gap-2.5 rounded-lg border px-3 py-2 text-left transition-colors",
                        selected
                          ? "border-accent/55 bg-accent/12 text-slate-100 shadow-[inset_0_1px_0_0_var(--surface-highlight)]"
                          : "border-line bg-[var(--surface-raised)] text-slate-300 hover:border-line-strong hover:bg-[var(--surface-hover)]",
                      )}
                    >
                      <span
                        className={cn(
                          "flex h-7 w-7 shrink-0 items-center justify-center rounded-lg border font-mono text-xs font-semibold",
                          providerAvatarTone(provider.id),
                        )}
                      >
                        {initial}
                      </span>
                      <div className="min-w-0 flex-1">
                        <div className="flex items-center justify-between gap-1.5">
                          <span className="truncate text-ui font-semibold">{label}</span>
                          {selected ? <Check className="h-3.5 w-3.5 shrink-0 text-accent" /> : null}
                        </div>
                        <div className="mt-0.5 flex items-center gap-1.5 font-mono text-micro text-slate-500">
                          <span className="truncate">{provider.id}</span>
                          {provider.models.length > 0 ? (
                            <span className="shrink-0">· {provider.models.length}</span>
                          ) : null}
                          {proto !== "openai" ? (
                            <span className="ml-auto shrink-0 rounded border border-line bg-[var(--surface-hover)] px-1 py-0.5 text-micro text-slate-400">
                              {proto}
                            </span>
                          ) : null}
                        </div>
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
          <div className="relative mt-2">
            <select
              aria-label={t("ai.provider")}
              value={draft.provider}
              onChange={(event) => onProvider(event.target.value)}
              className="h-9 w-full appearance-none rounded-lg border border-[var(--line-input)] bg-[var(--surface-input)] pl-3 pr-8 text-ui text-slate-200 outline-none transition-colors hover:border-[var(--line-input)]-strong focus:border-accent/55"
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
      </div>

      {/* 分区 2：套餐命名、模型矩阵与思考深度 */}
      {kind === "llm" ? (
        <div className="space-y-4 rounded-xl border border-line bg-[var(--surface-sunken)] p-4">
          <div className="grid gap-4 md:grid-cols-[minmax(0,1fr)_auto]">
            <div>
              <Label>{t("ai.planName")}</Label>
              <Input
                data-testid="llm-plan-name-input"
                value={draft.profileName ?? ""}
                onChange={(event) => onChange({ ...draft, profileName: event.target.value })}
                placeholder={t("ai.planNamePlaceholder")}
                className="h-9 text-ui"
              />
            </div>

            <div data-testid="llm-thinking-level-group">
              <Label>{t("ai.thinkingLevel")}</Label>
              {(() => {
                const liveMatch = liveModels.find((m) => m.model_id === draft.model);
                const liveLevels = buildThinkingLevelsFromRaw(liveMatch?.reasoning_levels);
                const regGroup = (registryGroups ?? []).find(
                  (g) => g.profile_id === (draft.profileId || draft.provider),
                );
                const regModel = regGroup?.models.find((m) => m.model_id === draft.model);
                const regLevels =
                  regModel?.supported_thinking_levels && regModel.supported_thinking_levels.length > 0
                    ? regModel.supported_thinking_levels
                    : null;
                const isReasoning =
                  liveMatch?.is_reasoning ??
                  regModel?.is_reasoning ??
                  isReasoningModelId(draft.model);
                const availableLevels: ThinkingLevel[] =
                  liveLevels ??
                  regLevels ??
                  (isReasoning ? ["off", "minimal", "low", "medium", "high"] : ["off"]);
                const effectiveSelected = availableLevels.includes(draft.thinkingLevel)
                  ? draft.thinkingLevel
                  : (availableLevels[0] ?? "off");
                return (
                  <div
                    role="group"
                    aria-label={t("ai.thinkingLevel")}
                    className="inline-flex flex-wrap gap-1 rounded-lg border border-line bg-[var(--surface-raised)] p-0.5"
                  >
                    {availableLevels.map((lvl) => {
                      const active = effectiveSelected === lvl;
                      return (
                        <button
                          key={lvl}
                          type="button"
                          data-testid={`thinking-level-${lvl}`}
                          aria-pressed={active}
                          disabled={availableLevels.length <= 1}
                          onClick={() =>
                            onChange({
                              ...draft,
                              thinkingLevel: lvl,
                              thinkingLevelDirty: true,
                            })
                          }
                          className={cn(
                            "rounded-md px-2.5 py-1 text-meta font-medium transition-colors",
                            availableLevels.length > 1 ? "cursor-pointer" : "cursor-default",
                            active
                              ? "bg-accent/18 text-accent-soft shadow-xs"
                              : "text-slate-500 hover:text-slate-200",
                          )}
                        >
                          {t(thinkingLabelKey(lvl))}
                        </button>
                      );
                    })}
                  </div>
                );
              })()}
            </div>
          </div>

          <div className="border-t border-line/60 pt-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <Label className="mb-0">{t("ai.planModels")}</Label>
              <button
                type="button"
                data-testid="llm-plan-fetch-models-btn"
                disabled={liveFetching}
                onClick={() => void fetchLivePlanModels()}
                className="inline-flex cursor-pointer items-center gap-1.5 rounded-lg border border-line bg-[var(--surface-raised)] px-2.5 py-1 font-mono text-micro font-medium text-slate-200 transition-colors hover:border-accent/45 hover:text-accent disabled:opacity-50"
              >
                <RefreshCw className={cn("h-3 w-3", liveFetching && "animate-spin text-accent")} />
                <span>{liveFetching ? t("ai.liveFetchingBtn") : t("ai.liveFetchBtn")}</span>
              </button>
            </div>

            <div className="mt-2 flex flex-wrap items-center gap-1.5">
              {dedupeModels(draft.model, draft.models).map((mId) => {
                const isPrimary = mId === draft.model;
                const reasoning = isReasoningModelId(mId);
                return (
                  <span
                    key={mId}
                    className={cn(
                      "inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 font-mono text-meta transition-colors",
                      isPrimary
                        ? "border-accent/55 bg-accent/15 font-medium text-accent-soft shadow-[var(--shadow-accent)]"
                        : "border-line bg-[var(--surface-raised)] text-slate-300 hover:border-line-strong",
                    )}
                  >
                    <button
                      type="button"
                      onClick={() => {
                        const modelReasoning =
                          liveModels.find((m) => m.model_id === mId)?.is_reasoning ??
                          reasoning;
                        onChange({
                          ...draft,
                          model: mId,
                          models: dedupeModels(mId, draft.models),
                          ...(!modelReasoning
                            ? { thinkingLevel: "off" as ThinkingLevel, thinkingLevelDirty: true }
                            : {}),
                        });
                      }}
                      title={t("ai.dirUseAsChat")}
                      className="inline-flex cursor-pointer items-center gap-1"
                    >
                      <span>{mId}</span>
                      {reasoning ? (
                        <span className="inline-flex items-center gap-0.5 rounded bg-accent/15 px-1 py-0.5 text-micro text-accent">
                          <Brain className="h-2.5 w-2.5" />
                          {t("ai.capReasoning")}
                        </span>
                      ) : null}
                    </button>
                    {isPrimary ? <Check className="h-3 w-3 shrink-0 text-accent" /> : null}
                    {dedupeModels(draft.model, draft.models).length > 1 ? (
                      <button
                        type="button"
                        onClick={() => removeModelFromPlan(mId)}
                        className="ml-0.5 cursor-pointer rounded p-0.5 text-slate-500 transition-colors hover:bg-[var(--surface-active)] hover:text-rose"
                        aria-label={t("common.remove")}
                      >
                        <X className="h-3 w-3" />
                      </button>
                    ) : null}
                  </span>
                );
              })}
            </div>

            {preset && preset.models.length > 0 ? (
              <div className="mt-2.5 flex flex-wrap items-center gap-1.5">
                <span className="text-meta text-slate-500">{t("ai.planPresetModels")}</span>
                {preset.models.map((pm) => {
                  const included = dedupeModels(draft.model, draft.models).includes(pm.id);
                  const reasoning = isReasoningModelId(pm.id);
                  return (
                    <button
                      key={pm.id}
                      type="button"
                      onClick={() => {
                        if (included) removeModelFromPlan(pm.id);
                        else addModelToPlan(pm.id);
                      }}
                      className={cn(
                        "inline-flex cursor-pointer items-center gap-1 rounded-md border px-2 py-0.5 font-mono text-meta transition-colors",
                        included
                          ? "border-accent/40 bg-accent/10 text-accent-soft"
                          : "border-line bg-[var(--surface-raised)] text-slate-400 hover:border-line-strong hover:text-slate-200",
                      )}
                    >
                      <span>
                        {included ? "✓ " : "+ "}
                        {pm.id}
                      </span>
                      {reasoning ? <Brain className="h-2.5 w-2.5 shrink-0 opacity-80" /> : null}
                    </button>
                  );
                })}
              </div>
            ) : null}

            {liveFetchError ? (
              <p
                data-testid="llm-plan-live-error"
                className="mt-2 rounded-lg border border-rose/30 bg-rose/10 px-2.5 py-1.5 font-mono text-micro text-rose"
              >
                {t("ai.liveFetchFailed")}: {liveFetchError}
              </p>
            ) : null}

            {liveModels.length > 0 ? (
              <div
                data-testid="llm-plan-live-models"
                className="mt-2.5 space-y-2 rounded-lg border border-accent/25 bg-accent/[0.04] p-3"
              >
                <div className="text-meta font-medium text-slate-300">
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
                          if (included) removeModelFromPlan(lm.model_id);
                          else addModelToPlan(lm.model_id);
                        }}
                        className={cn(
                          "inline-flex cursor-pointer items-center gap-1 rounded-md border px-2 py-0.5 font-mono text-micro transition-colors",
                          included
                            ? "border-accent/45 bg-accent/15 text-accent-soft"
                            : "border-line bg-[var(--surface-raised)] text-slate-300 hover:border-line-strong",
                        )}
                      >
                        <span>
                          {included ? "✓ " : "+ "}
                          {lm.model_id}
                        </span>
                        {lm.suggested_context_tokens ? (
                          <span className="text-micro text-slate-500">
                            {Math.round(lm.suggested_context_tokens / 1000)}K
                          </span>
                        ) : null}
                        {lm.supports_vision ? (
                          <span className="rounded border border-accent/25 bg-accent/10 px-1 py-0.2 text-micro text-accent-soft">
                            {t("ai.capVision")}
                          </span>
                        ) : null}
                        {reasoning ? <Brain className="h-2.5 w-2.5 shrink-0 opacity-80" /> : null}
                      </button>
                    );
                  })}
                </div>
              </div>
            ) : null}

            <div className="mt-2.5 flex items-center gap-2">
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
                className="h-8 font-mono text-meta"
                spellCheck={false}
              />
              <Button
                type="button"
                variant="secondary"
                size="sm"
                className="h-8 shrink-0 text-meta"
                data-testid="llm-plan-add-model-btn"
                disabled={!newModelInput.trim()}
                onClick={() => addModelToPlan(newModelInput)}
              >
                <Plus className="h-3.5 w-3.5" />
                {t("ai.planAddModelBtn")}
              </Button>
            </div>
          </div>
        </div>
      ) : null}

      {/* 分区 3：身份鉴权与安全凭据 */}
      <div className="space-y-3 rounded-xl border border-line bg-[var(--surface-sunken)] p-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2 text-meta font-semibold text-slate-200">
            <KeyRound className="h-3.5 w-3.5 text-accent" />
            <span>{t("ai.authType")}</span>
          </div>

          {kind === "llm" ? (
            <div
              role="group"
              aria-label={t("ai.authType")}
              className="inline-flex flex-wrap rounded-lg border border-line bg-[var(--surface-raised)] p-0.5"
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
                      "cursor-pointer rounded-md px-3 py-1 text-meta font-medium transition-colors",
                      active
                        ? "bg-[var(--surface-active)] text-slate-100"
                        : "text-slate-500 hover:text-slate-300",
                    )}
                  >
                    {item.label}
                  </button>
                );
              })}
            </div>
          ) : null}
        </div>

        {kind === "llm" ? (
          draft.authType === "none" ? null : draft.authType === "oauth" ? (
            <div className="space-y-3">
              <SecretInput
                label={t("ai.oauthToken")}
                hint={keySet && keyHint ? t("ai.keySaved", { hint: keyHint }) : undefined}
                value={draft.apiKey}
                placeholder={keySet ? "••••••••" : t("ai.oauthTokenPlaceholder")}
                showSecret={showSecret}
                onToggleShow={() => setShowSecret((v) => !v)}
                showAriaLabel={showSecret ? t("ai.hideToken") : t("ai.showToken")}
                onChange={(value) => onChange({ ...draft, apiKey: value })}
              />
              <OAuthLoginSection preferredProvider={draft.provider} />
            </div>
          ) : (
            <SecretInput
              label={t("ai.apiKey")}
              hint={keySet && keyHint ? t("ai.keySaved", { hint: keyHint }) : undefined}
              value={draft.apiKey}
              placeholder={
                keySet
                  ? "••••••••"
                  : envHint
                    ? t("ai.keyEnvPlaceholderNamed", { env: envHint })
                    : t("ai.keyEnvPlaceholder")
              }
              showSecret={showSecret}
              onToggleShow={() => setShowSecret((v) => !v)}
              showAriaLabel={showSecret ? t("ai.hideSecret") : t("ai.showSecret")}
              onChange={(value) => onChange({ ...draft, apiKey: value })}
            />
          )
        ) : showKey ? (
          <SecretInput
            label={t("ai.apiKey")}
            hint={keySet && keyHint ? t("ai.keySaved", { hint: keyHint }) : undefined}
            value={draft.apiKey}
            placeholder={
              keySet
                ? "••••••••"
                : envHint
                  ? t("ai.keyEnvPlaceholderNamed", { env: envHint })
                  : t("ai.keyEnvPlaceholder")
            }
            showSecret={showSecret}
            onToggleShow={() => setShowSecret((v) => !v)}
            showAriaLabel={showSecret ? t("ai.hideSecret") : t("ai.showSecret")}
            onChange={(value) => onChange({ ...draft, apiKey: value })}
          />
        ) : null}
      </div>

      {/* 分区 4：高级折叠抽屉 */}
      <div className="space-y-2.5">
        <div
          className={cn(
            "overflow-hidden rounded-xl border border-line bg-[var(--surface-sunken)]",
            isCustom && kind !== "llm" && "hidden",
          )}
        >
          <button
            type="button"
            onClick={() => setCustomOpen((value) => !value)}
            aria-expanded={customOpen}
            className="flex w-full cursor-pointer items-center gap-2 px-4 py-2.5 text-left text-ui font-medium text-slate-300 transition-colors hover:bg-[var(--surface-hover)] hover:text-slate-100"
          >
            <SlidersHorizontal className="h-3.5 w-3.5 text-accent/80" />
            <span className="flex-1">{t("ai.customSettings")}</span>
            <ChevronDown
              className={cn(
                "h-3.5 w-3.5 shrink-0 text-slate-500 transition-transform",
                customOpen ? "rotate-0" : "-rotate-90",
              )}
            />
          </button>
          {customOpen ? (
            <div className="space-y-3 border-t border-line/70 px-4 py-3">
              {!isCustom ? (
                <div className="grid gap-3 sm:grid-cols-2">
                  {kind === "llm" ? protocolSelect : null}
                  <div>
                    <Label>{t("ai.baseUrl")}</Label>
                    <Input
                      aria-label={t("ai.baseUrl")}
                      value={draft.baseUrl}
                      onChange={(event) => onChange({ ...draft, baseUrl: event.target.value })}
                      placeholder={preset?.base_url || t("ai.basePlaceholder")}
                      className="h-9 font-mono text-ui"
                      spellCheck={false}
                    />
                  </div>
                </div>
              ) : null}
              {kind === "llm" ? (
                <div className={cn("space-y-2", !isCustom && "border-t border-line/60 pt-3")}>
                  <div>
                    <Label>{t("ai.thinkingBudgets")}</Label>
                  </div>
                  <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 md:grid-cols-6">
                    {THINKING_BUDGET_LEVELS.map((lvl) => (
                      <div key={lvl}>
                        <span className="mb-1 block font-mono text-micro text-slate-400">
                          {t(thinkingLabelKey(lvl))}
                        </span>
                        <Input
                          type="number"
                          min={0}
                          step={512}
                          data-testid={`thinking-budget-${lvl}`}
                          aria-label={`${t("ai.thinkingBudgets")} ${lvl}`}
                          value={draft.thinkingBudgets[lvl] ?? ""}
                          onChange={(event) =>
                            onChange({
                              ...draft,
                              thinkingBudgetsDirty: true,
                              thinkingBudgets: {
                                ...draft.thinkingBudgets,
                                [lvl]: event.target.value,
                              },
                            })
                          }
                          placeholder="auto"
                          className="h-8 font-mono text-meta"
                        />
                      </div>
                    ))}
                  </div>
                </div>
              ) : null}
              {!isCustom ? children : null}
            </div>
          ) : null}
        </div>

        {kind === "llm" ? (
          <div className="overflow-hidden rounded-xl border border-line bg-[var(--surface-sunken)]">
            <button
              type="button"
              onClick={() => setRoleModelsOpen((value) => !value)}
              aria-expanded={roleModelsOpen}
              className="flex w-full cursor-pointer items-center gap-2 px-4 py-2.5 text-left text-ui font-medium text-slate-300 transition-colors hover:bg-[var(--surface-hover)] hover:text-slate-100"
            >
              <Layers className="h-3.5 w-3.5 text-accent/80" />
              <span className="flex-1">{t("ai.roleModelsTitle")}</span>
              <ChevronDown
                className={cn(
                  "h-3.5 w-3.5 shrink-0 text-slate-500 transition-transform",
                  roleModelsOpen ? "rotate-0" : "-rotate-90",
                )}
              />
            </button>
            {roleModelsOpen ? (
              <div className="space-y-3 border-t border-line/70 px-4 py-3">
                <div className="grid gap-3 sm:grid-cols-3">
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
                        className="h-9 font-mono text-ui"
                        spellCheck={false}
                      />
                    </div>
                  ))}
                </div>
              </div>
            ) : null}
          </div>
        ) : null}
      </div>

      {extra}
    </div>
  );
}
