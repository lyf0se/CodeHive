import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type Dispatch,
  type RefObject,
  type SetStateAction,
} from "react";
import {
  AlertTriangle,
  ArrowUp,
  Brain,
  Check,
  ChevronDown,
  ChevronRight,
  Clock3,
  Container,
  Eye,
  EyeOff,
  FileCode2,
  ListTodo,
  Loader2,
  Lock,
  MessageSquarePlus,
  Plus,
  RefreshCw,
  Search,
  Settings2,
  Sparkles,
  Square,
  X,
} from "lucide-react";

import { useI18n } from "@/i18n";
import { chatAttachmentSrc } from "@/lib/api";
import type {
  ChatAttachment,
  LLMProfileView,
  RegisteredModelView,
  RegisteredProviderGroupView,
  ThinkingLevel,
} from "@/lib/types";
import { cn } from "@/lib/utils";
import type { SendBehavior } from "@/store/sendBehavior";
import type { QueuedMessage } from "../chatQueue";
import { AddMenu, type AddMenuAction } from "../AddMenu";
import { ApprovalModeControl } from "../ApprovalModeControl";
import { ContextRing } from "../ContextRing";
import { PromptDialog } from "../PromptDialog";

const COMPOSER_REASONING_RE =
  /(reasoner|deepseek-r1|\bo1\b|\bo3\b|\bo4\b|qwq|qwen3|claude-(?:3-7|3\.7|4|sonnet-4|opus-4|haiku-4)|gemini-2\.5|thinking|spark-x|kimi-k2|glm-(?:4\.7|5)|mimo-v2|ring-2)/i;

function formatContextWindowBadge(tokens?: number): string {
  if (!tokens || tokens <= 0) return "";
  if (tokens >= 1_000_000) {
    const m = tokens / 1_000_000;
    return `${Number.isInteger(m) ? m : m.toFixed(1)}M`;
  }
  return `${Math.round(tokens / 1000)}K`;
}

function thinkingLevelLabelKey(level: ThinkingLevel): string {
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

/**
 * 输入框的斜杠 / @ 文件 / 命令菜单状态（原 AiPanel 内联字面量类型，随
 * seat 化一起显式导出，供编排层与 seat 共用）。
 */
export type ComposerMenu = {
  kind: "skill" | "file" | "command";
  query: string;
  scope?: "plus" | "slash";
};

/**
 * H5 第三刀 ③（docs/56）：AI 面板「输入区」区块 seat（props-only）。
 *
 * 从 AiPanel 巨石中整体迁出的 JSX（+ 菜单 / 技能与文件候选 / 排队消息 /
 * 输入框 / 底部动作条），DOM 输出与迁移前完全一致（seat 不渲染额外包裹
 * 元素）。草稿文本、菜单状态、发送行为偏好、排队消息均由编排层注入；
 * 命令执行、发送 / 插话 / 停止 / 发起 run 等涉及 API 与 store 的动作全部
 * 通过回调上抛。本组件不发请求、不订阅 store。
 */
export function ComposerSeat({
  input,
  composerRef,
  onInputChange,
  attachments = [],
  uploadingAttachments = false,
  onAddImages,
  onRemoveAttachment,
  supportsVision,
  pending,
  hasIndex: _hasIndex,
  hasConversation,
  sendBehavior,
  queued,
  removeQueued,
  menu,
  setMenu,
  menuIndex,
  setMenuIndex,
  menuListRef,
  menuOptions,
  menuTotal,
  addMenuSkills,
  onInsertCommand,
  onPickSkill,
  onPickFile,
  onOpenSkillDetail,
  onSend,
  onSendPlain,
  onInterject,
  onStop,
  runPending = false,
  requireIsolation = false,
  onToggleIsolation,
  promptDialog,
  onPromptDialogChange,
  onSubmitPrompt,
  usedPct,
  modelLabel,
  activeProfileId,
  llmProfiles = [],
  registryGroups,
  thinkingLevel,
  supportedThinkingLevels,
  onSelectModel,
  onSelectThinkingLevel,
  onSelectModelThinkingLevel,
  onRefreshModels,
  refreshingModels = false,
  onToggleModelVisibility,
  updatingVisibility = false,
  onOpenContext,
  onOpenModelSettings,
  activeMode,
  onClearMode,
  conversationId,
}: {
  input: string;
  /** 输入框 ref（编排层持有：草稿预填焦点 / 插入命令后抢焦点都用到）。 */
  composerRef: RefObject<HTMLTextAreaElement | null>;
  /** 输入变化：编排层统一负责 setInput 与斜杠 / @ 菜单探测。 */
  onInputChange: (value: string, caret: number) => void;
  attachments?: ChatAttachment[];
  uploadingAttachments?: boolean;
  onAddImages?: (files: FileList | File[]) => void;
  onRemoveAttachment?: (attachmentId: string) => void;
  supportsVision?: boolean;
  pending: boolean;
  hasIndex: boolean;
  /** 当前会话 ID（同配置会话切换时据此重置思考强度局部覆盖态）。 */
  conversationId?: string | null;
  /** 是否已有会话（插话按钮、上下文环显示都依赖它）。 */
  hasConversation: boolean;
  sendBehavior: SendBehavior;
  queued: QueuedMessage[];
  removeQueued: (id: string) => void;
  menu: ComposerMenu | null;
  setMenu: Dispatch<SetStateAction<ComposerMenu | null>>;
  menuIndex: number;
  setMenuIndex: Dispatch<SetStateAction<number>>;
  menuListRef: RefObject<HTMLDivElement | null>;
  menuOptions: Array<any>;
  menuTotal: number;
  /** 「+」菜单里的技能列表（编排层已把内置项与远端技能合并好）。 */
  addMenuSkills: { name: string; description: string }[];
  onInsertCommand: (action: AddMenuAction) => void;
  onPickSkill: (name: string) => void;
  onPickFile: (path: string) => void;
  /** 打开技能详情（编排层的 skillDetail 状态与详情查询留在编排层）。 */
  onOpenSkillDetail: (name: string) => void;
  onSend: () => void;
  /** 右下角发送按钮：原实现直接调 send()，不经过斜杠命令检查。 */
  onSendPlain: () => void;
  onInterject: () => void;
  onStop: () => void;
  onStartRun?: (goal: string) => void;
  runPending?: boolean;
  requireIsolation?: boolean;
  onToggleIsolation?: () => void;
  promptDialog: "goal" | "feedback" | null;
  onPromptDialogChange: (next: "goal" | "feedback" | null) => void;
  onSubmitPrompt: (value: string) => void;
  usedPct: number;
  /** 当前模型名（编排层来自 ai-config 查询；空值时 seat 回退为 —）。 */
  modelLabel: string | undefined;
  /** 当前激活套餐 ID */
  activeProfileId?: string;
  /** 已配置的模型套餐列表，供右下角模型选择器弹出切换 */
  llmProfiles?: LLMProfileView[];
  /** 来自 ModelRegistry 的统一 Provider 分组（含 ENV 自动发现及能力标签） */
  registryGroups?: RegisteredProviderGroupView[];
  /** 当前生效的默认思考强度 */
  thinkingLevel?: ThinkingLevel;
  /** 当前模型支持的思考强度列表 */
  supportedThinkingLevels?: ThinkingLevel[];
  /** 在弹出菜单里点击具体套餐下的模型进行一键切换 */
  onSelectModel?: (
    profileId: string,
    provider: string,
    modelId: string,
    thinkingLevel?: ThinkingLevel,
  ) => void;
  /** 兼容旧调用方：快速切换当前激活模型的思考强度 */
  onSelectThinkingLevel?: (level: ThinkingLevel) => void;
  /** 按模型独立设置思考强度（isActive=false 时仅保存该模型配置，不切换当前激活模型） */
  onSelectModelThinkingLevel?: (
    profileId: string,
    provider: string,
    modelId: string,
    level: ThinkingLevel,
    isActive: boolean,
  ) => void;
  /** 实时向远端接口刷新可用模型列表 */
  onRefreshModels?: () => void;
  refreshingModels?: boolean;
  /** 切换模型或供应商分组在聊天框选择器中的显示/隐藏状态 */
  onToggleModelVisibility?: (
    profileId: string,
    modelId: string | null,
    visible: boolean,
  ) => void;
  updatingVisibility?: boolean;
  onOpenContext: () => void;
  onOpenModelSettings: () => void;
  activeMode?: { type: "plan" | "goal" | "skill"; name?: string } | null;
  onClearMode?: () => void;
}) {
  const { t } = useI18n();
  const [deleteArmed, setDeleteArmed] = useState(false);
  const deleteArmedTimeoutRef = useRef<number | null>(null);
  const [modelPickerOpen, setModelPickerOpen] = useState(false);
  const [modelSearch, setModelSearch] = useState("");
  const [modelCursor, setModelCursor] = useState(0);
  const [managingVisibility, setManagingVisibility] = useState(false);
  const [expandedThinkingKey, setExpandedThinkingKey] = useState<string | null>(null);
  const [thinkingOverrides, setThinkingOverrides] = useState<Record<string, ThinkingLevel>>({});
  const [dragOver, setDragOver] = useState(false);
  const [previewAtt, setPreviewAtt] = useState<{ src: string; name: string } | null>(null);
  const imageInputRef = useRef<HTMLInputElement | null>(null);
  const modelPickerRef = useRef<HTMLDivElement | null>(null);
  const modelSearchInputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    setThinkingOverrides({});
  }, [registryGroups, activeProfileId, modelLabel, thinkingLevel, conversationId]);

  useEffect(() => {
    return () => {
      if (deleteArmedTimeoutRef.current) {
        window.clearTimeout(deleteArmedTimeoutRef.current);
      }
    };
  }, []);

  useEffect(() => {
    if (!modelPickerOpen) {
      setModelSearch("");
      setModelCursor(0);
      setManagingVisibility(false);
      setExpandedThinkingKey(null);
      return;
    }
    const focusTimer = window.setTimeout(() => {
      modelSearchInputRef.current?.focus();
    }, 0);
    const onPointerDown = (event: MouseEvent) => {
      const target = event.target as HTMLElement | null;
      if (!target) return;
      if (modelPickerRef.current?.contains(target)) return;
      setModelPickerOpen(false);
    };
    window.addEventListener("mousedown", onPointerDown);
    return () => {
      window.clearTimeout(focusTimer);
      window.removeEventListener("mousedown", onPointerDown);
    };
  }, [modelPickerOpen]);

  const effectiveGroups = useMemo<RegisteredProviderGroupView[]>(() => {
    if (registryGroups && registryGroups.length > 0) {
      return registryGroups;
    }
    const selectable = llmProfiles.filter(
      (profile) => profile.configured || profile.active || profile.models.length > 0,
    );
    return selectable.map((profile) => {
      const ids =
        profile.models && profile.models.length > 0
          ? profile.models
          : profile.model
            ? [profile.model]
            : [];
      const fallbackThinking: ThinkingLevel = profile.thinking_level ?? "off";
      return {
        profile_id: profile.id,
        name: profile.name,
        provider: profile.provider,
        base_url: profile.base_url,
        protocol: profile.protocol,
        auth_type: profile.auth_type,
        source: "profile",
        configured: profile.configured,
        active: profile.active,
        api_key_hint: profile.api_key_hint,
        thinking_level: fallbackThinking,
        models: ids.map((mId) => {
          const isReasoning =
            profile.is_reasoning ?? COMPOSER_REASONING_RE.test(mId);
          return {
            profile_id: profile.id,
            profile_name: profile.name,
            provider: profile.provider,
            model_id: mId,
            label: mId,
            base_url: profile.base_url,
            protocol: profile.protocol,
            auth_type: profile.auth_type,
            source: "profile",
            configured: profile.configured,
            active: profile.active && mId === modelLabel,
            api_key_hint: profile.api_key_hint,
            thinking_level: mId === profile.model ? fallbackThinking : "off",
            context_window: profile.context_window ?? 128000,
            max_output_tokens: profile.max_tokens ?? 8192,
            is_reasoning: isReasoning,
            supports_prompt_cache: false,
            supported_thinking_levels:
              profile.supported_thinking_levels && profile.supported_thinking_levels.length > 0
                ? profile.supported_thinking_levels
                : isReasoning
                  ? ["off", "minimal", "low", "medium", "high"]
                  : ["off"],
          };
        }),
      };
    });
  }, [registryGroups, llmProfiles, modelLabel]);

  const hasAnyHiddenModel = useMemo(
    () =>
      effectiveGroups.some(
        (group) =>
          group.hidden_in_picker ||
          group.models.some((model) => model.visible_in_picker === false),
      ),
    [effectiveGroups],
  );

  const filteredGroups = useMemo(() => {
    const tokens = modelSearch.trim().toLowerCase().split(/\s+/).filter(Boolean);
    return effectiveGroups
      .map((group) => {
        const models = group.models.filter((model) => {
          if (!managingVisibility && model.visible_in_picker === false) {
            return false;
          }
          if (tokens.length === 0) return true;
          const haystack =
            `${group.name} ${group.provider} ${group.protocol} ${model.model_id} ${model.label}`.toLowerCase();
          return tokens.every((tok) => haystack.includes(tok));
        });
        return { ...group, models };
      })
      .filter((group) => group.models.length > 0);
  }, [effectiveGroups, modelSearch, managingVisibility]);

  const flatOptions = useMemo(
    () =>
      filteredGroups.flatMap((group) =>
        group.models.map((model) => ({ group, model })),
      ),
    [filteredGroups],
  );

  useEffect(() => {
    setModelCursor(0);
  }, [modelSearch]);

  const activeThinking: ThinkingLevel = thinkingLevel ?? "off";

  const activeModelMatch = useMemo(() => {
    for (const group of effectiveGroups) {
      const isProfileActive =
        activeProfileId ? group.profile_id === activeProfileId : group.active;
      if (!isProfileActive && effectiveGroups.length > 1) continue;
      const found = group.models.find((m) => m.model_id === modelLabel);
      if (found) return { group, model: found };
    }
    if (modelLabel) {
      for (const group of effectiveGroups) {
        const found = group.models.find((m) => m.model_id === modelLabel);
        if (found) return { group, model: found };
      }
    }
    return null;
  }, [effectiveGroups, activeProfileId, modelLabel]);

  const activeSupportedThinkingLevels = useMemo<ThinkingLevel[]>(() => {
    const fromModel = activeModelMatch?.model.supported_thinking_levels;
    if (fromModel && fromModel.length > 0) return fromModel;
    if (supportedThinkingLevels && supportedThinkingLevels.length > 0) {
      return supportedThinkingLevels;
    }
    return [];
  }, [activeModelMatch, supportedThinkingLevels]);

  const cycleActiveThinkingLevel = useCallback(() => {
    if (activeSupportedThinkingLevels.length <= 1) return false;
    const currentIdx = activeSupportedThinkingLevels.indexOf(activeThinking);
    const nextLevel =
      activeSupportedThinkingLevels[
        (currentIdx + 1) % activeSupportedThinkingLevels.length
      ]!;
    if (activeModelMatch) {
      const key = `${activeModelMatch.group.profile_id}::${activeModelMatch.model.model_id}`;
      setThinkingOverrides((prev) => ({ ...prev, [key]: nextLevel }));
      if (onSelectModelThinkingLevel) {
        onSelectModelThinkingLevel(
          activeModelMatch.group.profile_id,
          activeModelMatch.group.provider,
          activeModelMatch.model.model_id,
          nextLevel,
          true,
        );
        return true;
      }
    }
    if (onSelectThinkingLevel) {
      onSelectThinkingLevel(nextLevel);
      return true;
    }
    return false;
  }, [
    activeSupportedThinkingLevels,
    activeThinking,
    activeModelMatch,
    onSelectModelThinkingLevel,
    onSelectThinkingLevel,
  ]);

  const resolveOptionThinking = useCallback(
    (group: RegisteredProviderGroupView, model: RegisteredModelView): ThinkingLevel => {
      const modelKey = `${group.profile_id}::${model.model_id}`;
      const isProfileActive =
        Boolean(group.active) || (Boolean(activeProfileId) && group.profile_id === activeProfileId);
      const isCurrent = isProfileActive && model.model_id === modelLabel;
      const modelLevels: ThinkingLevel[] =
        model.supported_thinking_levels && model.supported_thinking_levels.length > 0
          ? model.supported_thinking_levels
          : model.is_reasoning
            ? ["off", "minimal", "low", "medium", "high"]
            : ["off"];
      const rawModelThinking: ThinkingLevel =
        thinkingOverrides[modelKey] ?? (isCurrent ? activeThinking : model.thinking_level ?? "off");
      return modelLevels.includes(rawModelThinking) ? rawModelThinking : (modelLevels[0] ?? "off");
    },
    [thinkingOverrides, activeProfileId, modelLabel, activeThinking],
  );

  const pickModelOption = useCallback(
    (group: RegisteredProviderGroupView, model: RegisteredModelView) => {
      setModelPickerOpen(false);
      if (onSelectModel) {
        const nextThinking = resolveOptionThinking(group, model);
        onSelectModel(group.profile_id, group.provider, model.model_id, nextThinking);
      } else {
        onOpenModelSettings();
      }
    },
    [onSelectModel, onOpenModelSettings, resolveOptionThinking],
  );

  // 下拉框打开期间统一在 window 捕获键盘操作，确保焦点在搜索框或列表内都能稳定响应。
  useEffect(() => {
    if (!modelPickerOpen) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.isComposing) return;
      if (event.key === "Escape") {
        event.preventDefault();
        setModelPickerOpen(false);
        return;
      }
      if (event.shiftKey && event.key === "Tab") {
        if (cycleActiveThinkingLevel()) {
          event.preventDefault();
        }
        return;
      }
      if (event.key === "ArrowDown" && flatOptions.length > 0) {
        event.preventDefault();
        setModelCursor((idx) => (idx + 1) % flatOptions.length);
        return;
      }
      if (event.key === "ArrowUp" && flatOptions.length > 0) {
        event.preventDefault();
        setModelCursor((idx) => (idx - 1 + flatOptions.length) % flatOptions.length);
        return;
      }
      if (event.key === "Enter" && flatOptions.length > 0) {
        const target = event.target as HTMLElement | null;
        const isActionButton =
          Boolean(target?.closest("button")) &&
          !target?.closest("[data-testid='composer-model-picker-trigger']") &&
          !target?.closest("[data-testid^='picker-model-']");
        if (isActionButton) return;
        event.preventDefault();
        const picked = flatOptions[modelCursor] ?? flatOptions[0];
        if (picked) pickModelOption(picked.group, picked.model);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [modelPickerOpen, flatOptions, modelCursor, pickModelOption, cycleActiveThinkingLevel]);
  useEffect(() => {
    if (!previewAtt) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setPreviewAtt(null);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [previewAtt]);

  const blockedByVision = attachments.length > 0 && supportsVision === false;

  const triggerUploadImage = () => {
    setMenu(null);
    const trimmed = input.trim();
    if (/^\/(?:i(?:m(?:a(?:g(?:e)?)?)?)?)?$/i.test(trimmed)) {
      onInputChange("", 0);
    } else {
      const withTextMatch = /^\s*\/image\s+(.+)$/is.exec(input);
      if (withTextMatch) {
        const rest = withTextMatch[1];
        onInputChange(rest, rest.length);
      }
    }
    imageInputRef.current?.click();
  };

  return (
    <div className="shrink-0 border-t border-line bg-ink-900/40 p-2.5">
      {attachments.length > 0 || uploadingAttachments ? (
        <div
          data-testid="composer-attachments-bar"
          className="mb-2 flex flex-wrap items-center gap-2 px-1"
        >
          {attachments.map((att) => {
            const imgSrc = att.preview_url || chatAttachmentSrc(att.url);
            return (
              <div
                key={att.id}
                className="group relative h-14 w-14 shrink-0"
                title={att.name}
              >
                <button
                  type="button"
                  data-testid={`composer-attachment-preview-${att.id}`}
                  onClick={() => setPreviewAtt({ src: imgSrc, name: att.name })}
                  className="h-full w-full cursor-pointer overflow-hidden rounded-lg border border-line bg-ink-900/80 transition hover:border-accent/60"
                >
                  <img
                    src={imgSrc}
                    alt={att.name}
                    className="h-full w-full object-cover transition group-hover:scale-105"
                  />
                </button>
                {onRemoveAttachment ? (
                  <button
                    type="button"
                    data-testid={`composer-attachment-remove-${att.id}`}
                    onClick={() => onRemoveAttachment(att.id)}
                    aria-label={t("chat.removeImage")}
                    title={t("chat.removeImage")}
                    className="absolute -right-1 -top-1 flex h-4 w-4 cursor-pointer items-center justify-center rounded-full border border-ink-950 bg-black/80 text-white opacity-95 transition hover:bg-rose-600"
                  >
                    <X className="h-2.5 w-2.5" />
                  </button>
                ) : null}
              </div>
            );
          })}
          {uploadingAttachments ? (
            <div className="flex h-14 items-center gap-1.5 rounded-lg border border-dashed border-line px-2.5 text-micro text-slate-400">
              <Loader2 className="h-3.5 w-3.5 animate-spin text-accent" />
              <span>{t("chat.imageUploading")}</span>
            </div>
          ) : null}
        </div>
      ) : null}
      {blockedByVision ? (
        <div
          data-testid="composer-vision-warning"
          className="mb-2 flex items-center gap-1.5 rounded-lg border border-amber/35 bg-amber/10 px-2.5 py-1 text-[11px] text-amber"
        >
          <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
          <span>{t("chat.visionNotSupportedWarning")}</span>
        </div>
      ) : null}
      <div
        onDragOver={(event) => {
          if (!onAddImages) return;
          if (Array.from(event.dataTransfer.types).includes("Files")) {
            event.preventDefault();
            if (!dragOver) setDragOver(true);
          }
        }}
        onDragLeave={(event) => {
          if (!event.currentTarget.contains(event.relatedTarget as Node | null)) {
            setDragOver(false);
          }
        }}
        onDrop={(event) => {
          if (!onAddImages) return;
          setDragOver(false);
          const dropped = Array.from(event.dataTransfer.files || []).filter((file) =>
            file.type.startsWith("image/"),
          );
          if (dropped.length > 0) {
            event.preventDefault();
            onAddImages(dropped);
          }
        }}
        className={cn(
          "relative rounded-2xl border bg-ink-950/85 p-2 shadow-[var(--shadow-composer),inset_0_1px_0_0_var(--surface-highlight)] transition-all focus-within:border-accent/45 focus-within:ring-2 focus-within:ring-accent/12",
          dragOver ? "border-accent ring-2 ring-accent/25 bg-accent/[0.06]" : "border-line",
        )}
      >
        {menu?.kind === "command" ? (
          <AddMenu
            open
            query={menu.query}
            scope={menu.scope ?? "slash"}
            skills={addMenuSkills}
            selectedIndex={menuIndex}
            onClose={() => setMenu(null)}
            onSelect={(action) => {
              if (action === "image") {
                triggerUploadImage();
                return;
              }
              onInsertCommand(action);
            }}
            onSkill={onPickSkill}
          />
        ) : null}
        {menu && menu.kind !== "command" ? (
          <div
            ref={menuListRef}
            className="absolute bottom-full left-0 right-0 z-20 mb-1.5 max-h-64 overflow-y-auto rounded-lg border border-line bg-ink-900 p-1 shadow-2xl"
          >
            <div className="px-1.5 pb-1 font-mono text-tiny uppercase tracking-[0.12em] text-slate-600">
              {t(menu.kind === "skill" ? "chat.skillMenu" : "chat.fileMenu")}
            </div>
            {menuOptions.length ? (
              menu.kind === "skill" ? (
                (menuOptions as { name: string; description: string }[]).map((skill, index) => {
                  const builtin = skill.name === "remember" || skill.name === "memory";
                  return (
                    <div
                      key={skill.name}
                      className={cn(
                        "flex items-center rounded-md transition hover:bg-black/[0.05] dark:hover:bg-white/[0.05]",
                        index === menuIndex && "bg-black/[0.08] dark:bg-white/[0.08]",
                      )}
                    >
                      <button
                        type="button"
                        data-menu-index={index}
                        onClick={() => onPickSkill(skill.name)}
                        className="flex min-w-0 flex-1 items-start gap-2 px-1.5 py-1 text-left"
                      >
                        <span className="shrink-0 font-mono text-meta text-slate-200">
                          /{skill.name}
                        </span>
                        <span className="min-w-0 flex-1 truncate text-micro text-slate-500">
                          {skill.description}
                        </span>
                      </button>
                      {!builtin ? (
                        <button
                          type="button"
                          title={t("chat.skillDetail")}
                          aria-label={t("chat.skillDetail")}
                          onClick={(event) => {
                            event.stopPropagation();
                            onOpenSkillDetail(skill.name);
                            setMenu(null);
                          }}
                          className="mr-1 rounded p-0.5 text-slate-600 transition hover:text-slate-200"
                        >
                          <ChevronRight className="h-3 w-3" />
                        </button>
                      ) : null}
                    </div>
                  );
                })
              ) : (
                (menuOptions as { path: string }[]).map((file, index) => (
                  <button
                    key={file.path}
                    type="button"
                    data-menu-index={index}
                    onClick={() => onPickFile(file.path)}
                    className={cn(
                      "flex w-full items-center gap-2 rounded-md px-1.5 py-1 text-left transition hover:bg-black/[0.05] dark:hover:bg-white/[0.05]",
                      index === menuIndex && "bg-black/[0.08] dark:bg-white/[0.08]",
                    )}
                  >
                    <FileCode2 className="h-3 w-3 shrink-0 text-slate-600" />
                    <span className="min-w-0 flex-1 truncate font-mono text-micro text-slate-300">
                      {file.path}
                    </span>
                  </button>
                ))
              )
            ) : (
              <p className="px-1.5 py-2 text-micro text-slate-600">
                {menu.kind === "file" && !menu.query
                  ? t("chat.fileMenuHint")
                  : t("chat.menuEmpty")}
              </p>
            )}
            {menuTotal > menuOptions.length ? (
              <p className="px-1.5 pb-0.5 pt-1 text-tiny text-slate-600">
                {t("chat.menuMore", { count: menuTotal - menuOptions.length })}
              </p>
            ) : null}
          </div>
        ) : null}
        {queued.length ? (
          <div className="mb-1 max-h-20 space-y-1 overflow-y-auto">
            {queued.map((item) => (
              <div
                key={item.id}
                data-testid="queued-message"
                className="flex items-center gap-1.5 rounded-md border border-line bg-white/[0.02] px-1.5 py-1 text-micro text-slate-400"
              >
                <Clock3 className="h-2.5 w-2.5 shrink-0 text-slate-600" />
                <span className="min-w-0 flex-1 truncate" title={item.text}>
                  {item.text}
                </span>
                <button
                  type="button"
                  onClick={() => removeQueued(item.id)}
                  aria-label={t("chat.removeQueued")}
                  title={t("chat.removeQueued")}
                  className="rounded p-0.5 text-slate-600 transition hover:text-slate-300"
                >
                  <X className="h-2.5 w-2.5" />
                </button>
              </div>
            ))}
          </div>
        ) : null}
        {dragOver ? (
          <div className="mb-1 flex items-center justify-center rounded-lg border border-dashed border-accent/60 bg-accent/10 py-1 text-[11px] font-medium text-accent">
            {t("chat.imageDropHint")}
          </div>
        ) : null}
        <div
          className="relative flex min-h-[56px] w-full flex-wrap items-start gap-x-1.5 gap-y-1 p-1 cursor-text"
          onClick={(e) => {
            if (e.target !== composerRef.current) {
              composerRef.current?.focus();
            }
          }}
        >
          {activeMode ? (
            <span
              data-testid="composer-mode-chip"
              className={cn(
                "inline-flex shrink-0 items-center gap-1.5 rounded-md px-2 py-0.5 font-mono text-tiny select-none transition mt-0.5",
                deleteArmed
                  ? "border border-rose-500/60 bg-rose-500/20 text-rose-500 dark:text-rose-300 ring-1 ring-rose-500/30 scale-95"
                  : activeMode.type === "plan"
                    ? "border border-accent/40 bg-accent/15 text-accent font-medium"
                    : activeMode.type === "goal"
                      ? "border border-amber-500/40 bg-amber-500/15 text-amber-600 dark:text-amber-300 font-medium"
                      : "border border-violet-500/40 bg-violet-500/15 text-violet-600 dark:text-violet-300 font-medium",
              )}
            >
              {activeMode.type === "plan" ? (
                <ListTodo className="h-3 w-3" />
              ) : activeMode.type === "goal" ? (
                <Clock3 className="h-3 w-3" />
              ) : (
                <Sparkles className="h-3 w-3" />
              )}
              <span>
                {activeMode.type === "plan"
                  ? "plan"
                  : activeMode.type === "goal"
                    ? "goal"
                    : activeMode.name ?? "skill"}
              </span>
            </span>
          ) : null}
          <textarea
            ref={composerRef}
            value={input}
            onChange={(event) => {
              if (deleteArmed) setDeleteArmed(false);
              onInputChange(
                event.target.value,
                event.target.selectionStart ?? event.target.value.length,
              );
            }}
            onPaste={(event) => {
              if (!onAddImages) return;
              const items = Array.from(event.clipboardData?.items || []);
              const pastedImages: File[] = [];
              for (const item of items) {
                if (item.kind === "file" && item.type.startsWith("image/")) {
                  const file = item.getAsFile();
                  if (file) pastedImages.push(file);
                }
              }
              if (pastedImages.length > 0) {
                event.preventDefault();
                onAddImages(pastedImages);
              }
            }}
            onKeyDown={(event) => {
              if (menu) {
                if (event.key === "Escape") {
                  event.preventDefault();
                  setMenu(null);
                  return;
                }
                if (event.key === "ArrowDown" || event.key === "ArrowUp") {
                  event.preventDefault();
                  if (menuOptions.length) {
                    const step = event.key === "ArrowDown" ? 1 : -1;
                    setMenuIndex(
                      (index) => (index + step + menuOptions.length) % menuOptions.length,
                    );
                  }
                  return;
                }
                if (event.key === "Enter" && menuOptions.length) {
                  event.preventDefault();
                  const option = menuOptions[menuIndex];
                  if (menu.kind === "command") {
                    const item = option as unknown as {
                      type: "action" | "skill";
                      id?: AddMenuAction;
                      name?: string;
                    };
                    if (item.type === "action" && item.id) {
                      if (item.id === "image") {
                        triggerUploadImage();
                      } else {
                        onInsertCommand(item.id);
                      }
                    } else if (item.name) {
                      onPickSkill(item.name);
                    }
                    return;
                  }
                  if (menu.kind === "skill") {
                    onPickSkill((option as { name: string }).name);
                  } else {
                    onPickFile((option as { path: string }).path);
                  }
                  return;
                }
                if (event.key === "Enter" && !menuOptions.length && menu.kind === "command") {
                  event.preventDefault();
                  return;
                }
              }
              if (event.nativeEvent.isComposing) return;
              if (!modelPickerOpen && event.shiftKey && event.key === "Tab") {
                if (cycleActiveThinkingLevel()) {
                  event.preventDefault();
                }
                return;
              }
              if (event.key === "Backspace" && !input && activeMode && onClearMode) {
                event.preventDefault();
                if (deleteArmed) {
                  setDeleteArmed(false);
                  if (deleteArmedTimeoutRef.current) {
                    window.clearTimeout(deleteArmedTimeoutRef.current);
                    deleteArmedTimeoutRef.current = null;
                  }
                  onClearMode();
                } else {
                  setDeleteArmed(true);
                  if (deleteArmedTimeoutRef.current) {
                    window.clearTimeout(deleteArmedTimeoutRef.current);
                  }
                  deleteArmedTimeoutRef.current = window.setTimeout(() => {
                    setDeleteArmed(false);
                  }, 1800);
                }
                return;
              }
              if (event.key !== "Backspace" && deleteArmed) {
                setDeleteArmed(false);
              }
              if (event.key === "Enter" && !event.shiftKey) {
                event.preventDefault();
                setMenu(null);
                if (pending) {
                  if (!input.trim()) return;
                  const secondary = event.ctrlKey || event.metaKey;
                  const mode: SendBehavior = secondary
                    ? sendBehavior === "queue"
                      ? "interject"
                      : "queue"
                    : sendBehavior;
                  if (mode === "queue" || !hasConversation) {
                    onSend();
                  } else {
                    void onInterject();
                  }
                  return;
                }
                if (!input.trim() && !activeMode && attachments.length === 0) return;
                if (uploadingAttachments || blockedByVision) return;
                onSend();
              }
            }}
            rows={1}
            placeholder={
              pending
                ? t("chat.queueInterjectPlaceholder")
                : activeMode?.type === "plan"
                  ? "与智能体讨论实现方案，完成后将输出执行计划文档..."
                  : activeMode?.type === "goal"
                    ? "输入长程自主运行目标，智能体将自主推进直到目标达成..."
                    : activeMode?.type === "skill"
                      ? `针对 /${activeMode.name} 技能提出具体需求...`
                      : t("chat.composerPlaceholder")
            }
            className={cn(
              "flex-1 min-w-[120px] resize-none border-0 bg-transparent px-1 py-0.5 text-ui leading-relaxed outline-none shadow-none",
              "text-slate-800 dark:text-slate-200 placeholder:text-slate-400 dark:placeholder:text-slate-600",
              "focus:outline-none focus:ring-0 focus:border-transparent",
              activeMode ? "min-h-[28px]" : "min-h-[56px]",
            )}
          />
        </div>
        <div ref={modelPickerRef} className="relative mt-1.5 flex items-center justify-between gap-2">
          <div className="flex min-w-0 flex-1 items-center gap-1.5">
            <button
              type="button"
              data-command-trigger
              onClick={() => {
                setMenu((current) =>
                  current?.kind === "command"
                    ? null
                    : { kind: "command", query: "", scope: "plus" },
                );
                composerRef.current?.focus();
              }}
              title={t("chat.addMenu")}
              aria-label={t("chat.addMenu")}
              className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg text-slate-500 transition hover:bg-black/[0.05] dark:hover:bg-white/[0.06] hover:text-slate-200"
            >
              <Plus className="h-4 w-4" />
            </button>
            {onAddImages ? (
              <input
                ref={imageInputRef}
                type="file"
                accept="image/png,image/jpeg,image/webp,image/gif"
                multiple
                data-testid="composer-image-input"
                className="hidden"
                onChange={(event) => {
                  const files = event.target.files;
                  if (files && files.length > 0) {
                    onAddImages(files);
                  }
                  event.target.value = "";
                }}
              />
            ) : null}
            <PromptDialog
              open={promptDialog === "goal"}
              title={t("chat.add.goal")}
              hint={t("chat.add.goalHint")}
              placeholder={t("chat.goalPlaceholder")}
              onClose={() => onPromptDialogChange(null)}
              onSubmit={onSubmitPrompt}
            />
            <PromptDialog
              open={promptDialog === "feedback"}
              title={t("chat.add.feedback")}
              hint={t("chat.add.feedbackHint")}
              placeholder={t("chat.feedbackPlaceholder")}
              onClose={() => onPromptDialogChange(null)}
              onSubmit={onSubmitPrompt}
            />

            {/* 模型选择触发按钮（开启思考强度时内联只读徽标，点击展开下拉面板调整） */}
            <button
              type="button"
              data-testid="composer-model-picker-trigger"
              onClick={() => setModelPickerOpen((open) => !open)}
              title={t("chat.modelSelect")}
              aria-label={t("chat.modelSelect")}
              aria-expanded={modelPickerOpen}
              className={cn(
                "flex h-7 min-w-0 max-w-full items-center gap-1.5 rounded-lg border px-2 font-mono text-micro transition",
                modelPickerOpen
                  ? "border-accent/45 bg-accent/[0.08] text-accent"
                  : "border-line/80 bg-black/[0.025] text-slate-300 hover:bg-black/[0.05] hover:text-slate-100 dark:bg-white/[0.03] dark:hover:bg-white/[0.06]",
              )}
            >
              <Sparkles className="h-2.5 w-2.5 shrink-0 text-accent" />
              <span className="max-w-[180px] truncate">{modelLabel || "—"}</span>
              {activeThinking !== "off" ? (
                <span
                  data-testid="composer-active-thinking-badge"
                  className="shrink-0 font-normal text-slate-400"
                >
                  {t(thinkingLevelLabelKey(activeThinking))}
                </span>
              ) : null}
              <ChevronDown
                className={cn(
                  "h-3 w-3 shrink-0 text-slate-500 transition-transform",
                  modelPickerOpen && "rotate-180 text-accent",
                )}
              />
            </button>
          </div>

          {modelPickerOpen ? (
            <div
              data-testid="composer-model-picker-popover"
              className="float-surface popover-enter absolute inset-x-0 bottom-full z-30 mb-2 w-full max-w-sm overflow-hidden rounded-xl border border-line-strong"
            >
                  <div className="border-b border-line/70 px-2.5 py-2 space-y-1.5">
                    <div className="flex items-center justify-between gap-2">
                      <span className="min-w-0 truncate font-mono text-tiny uppercase tracking-[0.08em] text-slate-400">
                        {t("chat.modelSelectTitle")}
                      </span>
                      <div className="flex shrink-0 items-center gap-1.5">
                        {onToggleModelVisibility ? (
                          <button
                            type="button"
                            data-testid="composer-model-manage-visibility-btn"
                            onClick={() => setManagingVisibility((prev) => !prev)}
                            title={t("chat.modelToggleVisible")}
                            className={cn(
                              "inline-flex items-center gap-1 whitespace-nowrap rounded-md border px-1.5 py-0.5 font-mono text-[10px] transition",
                              managingVisibility
                                ? "border-accent/45 bg-accent/15 text-accent"
                                : "border-line bg-white/[0.03] text-slate-300 hover:border-accent/40 hover:text-accent",
                            )}
                          >
                            <Eye className="h-2.5 w-2.5 shrink-0" />
                            <span>
                              {managingVisibility
                                ? t("chat.modelManageDone")
                                : t("chat.modelManageVisibility")}
                            </span>
                          </button>
                        ) : null}
                        {onRefreshModels ? (
                          <button
                            type="button"
                            data-testid="composer-model-refresh-btn"
                            onClick={onRefreshModels}
                            disabled={refreshingModels}
                            title={t("chat.modelRefresh")}
                            className="inline-flex items-center gap-1 whitespace-nowrap rounded-md border border-line bg-white/[0.03] px-1.5 py-0.5 font-mono text-[10px] text-slate-300 transition hover:border-accent/40 hover:text-accent disabled:opacity-50"
                          >
                            <RefreshCw
                              className={cn(
                                "h-2.5 w-2.5 shrink-0",
                                refreshingModels && "animate-spin text-accent",
                              )}
                            />
                            <span>
                              {refreshingModels ? t("chat.modelRefreshing") : t("chat.modelRefresh")}
                            </span>
                          </button>
                        ) : null}
                      </div>
                    </div>
                    <div className="relative flex items-center">
                      <Search className="pointer-events-none absolute left-2 h-3 w-3 text-slate-500" />
                      <input
                        ref={modelSearchInputRef}
                        type="text"
                        data-testid="composer-model-search"
                        value={modelSearch}
                        onChange={(event) => setModelSearch(event.target.value)}
                        placeholder={t("chat.modelSearchPlaceholder")}
                        className="h-7 w-full rounded-lg border border-line bg-ink-950/70 pl-7 pr-6 text-micro text-slate-200 placeholder:text-slate-500 outline-none focus:border-accent/45"
                        spellCheck={false}
                      />
                      {modelSearch ? (
                        <button
                          type="button"
                          onClick={() => setModelSearch("")}
                          aria-label={t("common.clear")}
                          className="absolute right-1.5 rounded p-0.5 text-slate-500 hover:text-slate-200"
                        >
                          <X className="h-3 w-3" />
                        </button>
                      ) : null}
                    </div>
                  </div>

                  <div className="max-h-72 overflow-y-auto p-1.5 space-y-1.5">
                    {filteredGroups.length > 0 ? (
                      filteredGroups.map((group) => {
                        const isProfileActive = activeProfileId
                          ? group.profile_id === activeProfileId
                          : group.active;
                        const groupVisible =
                          !group.hidden_in_picker &&
                          group.models.some((m) => m.visible_in_picker !== false);
                        return (
                          <div
                            key={group.profile_id}
                            className="rounded-lg border border-line/50 bg-white/[0.02] p-1"
                          >
                            <div className="flex items-center gap-1.5 px-2 py-1">
                              <span
                                className={cn(
                                  "h-1.5 w-1.5 shrink-0 rounded-full",
                                  group.configured ? "bg-mint" : "bg-amber",
                                )}
                              />
                              <span className="truncate text-micro font-medium text-slate-300">
                                {group.name}
                              </span>
                              <span className="rounded border border-line/80 bg-white/[0.03] px-1 py-0.5 font-mono text-[9px] uppercase text-slate-400">
                                {group.protocol || "openai"}
                              </span>
                              {group.source === "env" ? (
                                <span className="rounded border border-mint/30 bg-mint/10 px-1 py-0.5 font-mono text-[9px] text-mint">
                                  {t("ai.envSourceBadge")}
                                </span>
                              ) : null}
                              {group.live_synced ? (
                                <span className="rounded border border-accent/35 bg-accent/10 px-1 py-0.5 font-mono text-[9px] text-accent">
                                  {t("chat.modelLiveBadge")}
                                </span>
                              ) : null}
                              <div className="ml-auto flex shrink-0 items-center gap-1.5">
                                {group.api_key_hint ? (
                                  <span className="font-mono text-[10px] text-slate-500">
                                    {group.api_key_hint}
                                  </span>
                                ) : null}
                                {managingVisibility && onToggleModelVisibility ? (
                                  <button
                                    type="button"
                                    data-testid={`picker-toggle-group-${group.profile_id}`}
                                    disabled={updatingVisibility}
                                    onClick={() =>
                                      onToggleModelVisibility(
                                        group.profile_id,
                                        null,
                                        !groupVisible,
                                      )
                                    }
                                    title={
                                      groupVisible
                                        ? t("ai.modelVisibleInChat")
                                        : t("ai.modelHiddenInChat")
                                    }
                                    className={cn(
                                      "inline-flex items-center rounded border px-1 py-0.5 transition disabled:opacity-50",
                                      groupVisible
                                        ? "border-line/80 bg-white/[0.04] text-slate-300 hover:border-accent/40 hover:text-accent"
                                        : "border-amber/30 bg-amber/10 text-amber hover:border-accent/40 hover:text-accent",
                                    )}
                                  >
                                    {groupVisible ? (
                                      <Eye className="h-2.5 w-2.5" />
                                    ) : (
                                      <EyeOff className="h-2.5 w-2.5" />
                                    )}
                                  </button>
                                ) : null}
                              </div>
                            </div>

                            <div className="mt-0.5 space-y-1">
                              {group.models.map((model) => {
                                const flatIdx = flatOptions.findIndex(
                                  (opt) =>
                                    opt.group.profile_id === group.profile_id &&
                                    opt.model.model_id === model.model_id,
                                );
                                const isFocused = flatIdx === modelCursor && flatIdx >= 0;
                                const isCurrent =
                                  isProfileActive && model.model_id === modelLabel;
                                const ctxBadge = formatContextWindowBadge(model.context_window);
                                const isModelHidden = model.visible_in_picker === false;
                                const modelKey = `${group.profile_id}::${model.model_id}`;
                                const modelLevels: ThinkingLevel[] =
                                  model.supported_thinking_levels &&
                                  model.supported_thinking_levels.length > 0
                                    ? model.supported_thinking_levels
                                    : model.is_reasoning
                                      ? ["off", "minimal", "low", "medium", "high"]
                                      : ["off"];
                                const rawModelThinking: ThinkingLevel =
                                  thinkingOverrides[modelKey] ??
                                  (isCurrent ? activeThinking : model.thinking_level ?? "off");
                                const effectiveModelThinking: ThinkingLevel = modelLevels.includes(
                                  rawModelThinking,
                                )
                                  ? rawModelThinking
                                  : (modelLevels[0] ?? "off");
                                const hasAdjustableThinking = modelLevels.length > 1;
                                const isFixedReasoning =
                                  modelLevels.length === 1 &&
                                  (modelLevels[0] !== "off" || Boolean(model.is_reasoning));
                                const isThinkingExpanded =
                                  hasAdjustableThinking &&
                                  !managingVisibility &&
                                  (expandedThinkingKey !== null
                                    ? expandedThinkingKey === modelKey
                                    : isCurrent);
                                return (
                                  <div
                                    key={`${group.profile_id}-${model.model_id}`}
                                    className={cn(
                                      "rounded-md transition",
                                      isModelHidden && "opacity-50",
                                      isCurrent
                                        ? "bg-accent/12 ring-1 ring-accent/25"
                                        : isThinkingExpanded
                                          ? "bg-white/[0.05] ring-1 ring-line"
                                          : isFocused
                                            ? "bg-white/[0.08]"
                                            : "hover:bg-black/[0.05] dark:hover:bg-white/[0.05]",
                                    )}
                                  >
                                    <div className="flex items-center gap-1 px-1 py-0.5">
                                      <button
                                        type="button"
                                        data-testid={`picker-model-${group.profile_id}-${model.model_id}`}
                                        onMouseEnter={() => {
                                          if (flatIdx >= 0) setModelCursor(flatIdx);
                                        }}
                                        onClick={() => pickModelOption(group, model)}
                                        className="flex min-w-0 flex-1 items-center justify-between gap-2 rounded px-1.5 py-1 text-left font-mono text-micro transition"
                                      >
                                        <span
                                          className={cn(
                                            "min-w-0 flex-1 truncate",
                                            isCurrent ? "text-accent font-medium" : "text-slate-300",
                                          )}
                                        >
                                          {model.model_id}
                                        </span>
                                        <span className="flex shrink-0 items-center gap-1">
                                          {model.supports_vision ? (
                                            <span
                                              data-testid={`picker-vision-${group.profile_id}-${model.model_id}`}
                                              title={t("ai.capVision")}
                                              className="rounded border border-sky-400/25 bg-sky-400/10 px-1 py-0.5 text-[9px] text-sky-300"
                                            >
                                              {t("ai.capVision")}
                                            </span>
                                          ) : null}
                                          {ctxBadge ? (
                                            <span className="rounded border border-line/70 bg-white/[0.02] px-1 py-0.5 text-[9px] text-slate-400">
                                              {ctxBadge}
                                            </span>
                                          ) : null}
                                          {isCurrent ? (
                                            <Check className="h-3 w-3 text-accent" />
                                          ) : null}
                                        </span>
                                      </button>

                                      {managingVisibility && onToggleModelVisibility ? (
                                        <button
                                          type="button"
                                          data-testid={`picker-toggle-visible-${group.profile_id}-${model.model_id}`}
                                          disabled={updatingVisibility}
                                          onClick={() =>
                                            onToggleModelVisibility(
                                              group.profile_id,
                                              model.model_id,
                                              isModelHidden,
                                            )
                                          }
                                          title={
                                            isModelHidden
                                              ? t("ai.modelHiddenInChat")
                                              : t("ai.modelVisibleInChat")
                                          }
                                          className={cn(
                                            "shrink-0 rounded-md border p-1 transition disabled:opacity-50",
                                            isModelHidden
                                              ? "border-amber/30 bg-amber/10 text-amber hover:border-accent/40 hover:text-accent"
                                              : "border-line/70 bg-white/[0.03] text-slate-300 hover:border-accent/40 hover:text-accent",
                                          )}
                                        >
                                          {isModelHidden ? (
                                            <EyeOff className="h-3 w-3" />
                                          ) : (
                                            <Eye className="h-3 w-3" />
                                          )}
                                        </button>
                                      ) : hasAdjustableThinking ? (
                                        <button
                                          type="button"
                                          data-testid={`picker-thinking-toggle-${group.profile_id}-${model.model_id}`}
                                          onClick={(event) => {
                                            event.stopPropagation();
                                            setExpandedThinkingKey(
                                              isThinkingExpanded ? "__none__" : modelKey,
                                            );
                                          }}
                                          aria-expanded={isThinkingExpanded}
                                          title={t("chat.thinkingTooltip", {
                                            level: t(thinkingLevelLabelKey(effectiveModelThinking)),
                                          })}
                                          className={cn(
                                            "inline-flex shrink-0 items-center gap-0.5 rounded border border-line/70 bg-white/[0.02] px-1.5 py-0.5 font-mono text-[10px] transition",
                                            effectiveModelThinking !== "off"
                                              ? "text-slate-300 hover:border-line-strong hover:text-slate-100"
                                              : "text-slate-500 hover:border-line-strong hover:text-slate-300",
                                          )}
                                        >
                                          <Brain className="h-2.5 w-2.5 shrink-0" />
                                          <span>{t(thinkingLevelLabelKey(effectiveModelThinking))}</span>
                                        </button>
                                      ) : isFixedReasoning ? (
                                        <span
                                          data-testid={`picker-thinking-fixed-${group.profile_id}-${model.model_id}`}
                                          title={t("chat.thinkingFixedTooltip", {
                                            level: t(thinkingLevelLabelKey(effectiveModelThinking)),
                                          })}
                                          className="inline-flex shrink-0 items-center gap-0.5 rounded border border-line/70 bg-white/[0.02] px-1.5 py-0.5 font-mono text-[10px] text-slate-300"
                                        >
                                          <Brain className="h-2.5 w-2.5 shrink-0" />
                                          <span>{t(thinkingLevelLabelKey(effectiveModelThinking))}</span>
                                          <Lock className="h-2 w-2 shrink-0 opacity-70" />
                                        </span>
                                      ) : null}
                                    </div>

                                    {isThinkingExpanded ? (
                                      <div className="flex flex-wrap items-center justify-between gap-2 border-t border-line/50 px-2 py-1.5">
                                        <span className="flex items-center gap-1 text-[10.5px] text-slate-400">
                                          <Brain className="h-2.5 w-2.5 shrink-0 text-accent" />
                                          <span>思考强度</span>
                                          {model.is_reasoning ? (
                                            <span className="rounded bg-accent/10 px-1 py-0.5 font-mono text-[9px] text-accent">
                                              {t("ai.capReasoning")}
                                            </span>
                                          ) : null}
                                        </span>
                                        <div className="inline-flex flex-wrap items-center gap-0.5 rounded-md border border-line bg-ink-950/70 p-0.5">
                                          {modelLevels.map((lvl) => (
                                            <button
                                              key={lvl}
                                              type="button"
                                              data-testid={`picker-thinking-${group.profile_id}-${model.model_id}-${lvl}`}
                                              onClick={(event) => {
                                                event.stopPropagation();
                                                setThinkingOverrides((prev) => ({
                                                  ...prev,
                                                  [modelKey]: lvl,
                                                }));
                                                if (onSelectModelThinkingLevel) {
                                                  onSelectModelThinkingLevel(
                                                    group.profile_id,
                                                    group.provider,
                                                    model.model_id,
                                                    lvl,
                                                    isCurrent,
                                                  );
                                                } else if (isCurrent && onSelectThinkingLevel) {
                                                  onSelectThinkingLevel(lvl);
                                                }
                                              }}
                                              className={cn(
                                                "cursor-pointer rounded px-1.5 py-0.5 font-mono text-[10px] transition",
                                                effectiveModelThinking === lvl
                                                  ? "bg-black/[0.07] font-medium text-slate-100 dark:bg-white/[0.1]"
                                                  : "text-slate-500 hover:text-slate-200",
                                              )}
                                            >
                                              {t(thinkingLevelLabelKey(lvl))}
                                            </button>
                                          ))}
                                        </div>
                                      </div>
                                    ) : null}
                                  </div>
                                );
                              })}
                            </div>
                          </div>
                        );
                      })
                    ) : (
                      <div className="px-2.5 py-3 text-center text-micro text-slate-500 space-y-1.5">
                        <div>
                          {modelSearch.trim()
                            ? t("chat.modelNoMatch")
                            : hasAnyHiddenModel
                              ? t("chat.modelHiddenHint")
                              : t("chat.modelEmpty")}
                        </div>
                        {!modelSearch.trim() && hasAnyHiddenModel && onToggleModelVisibility ? (
                          <button
                            type="button"
                            onClick={() => setManagingVisibility(true)}
                            className="inline-flex items-center gap-1 rounded-md border border-accent/35 bg-accent/10 px-2 py-0.5 text-[11px] text-accent transition hover:bg-accent/20"
                          >
                            <Eye className="h-3 w-3" />
                            <span>{t("chat.modelManageVisibility")}</span>
                          </button>
                        ) : null}
                      </div>
                    )}
                  </div>

                  <div className="flex items-center justify-between gap-2 border-t border-line/70 bg-white/[0.01] p-1.5">
                    <button
                      type="button"
                      data-testid="composer-open-model-settings"
                      onClick={() => {
                        setModelPickerOpen(false);
                        onOpenModelSettings();
                      }}
                      className="flex items-center gap-1.5 whitespace-nowrap rounded-lg px-2 py-1 text-left text-micro text-slate-300 transition hover:bg-black/[0.05] dark:hover:bg-white/[0.06] hover:text-slate-100"
                    >
                      <Settings2 className="h-3.5 w-3.5 shrink-0 text-slate-400" />
                      <span>{t("chat.modelManagePlans")}</span>
                    </button>
                  </div>
            </div>
          ) : null}

          <div className="flex shrink-0 items-center gap-1.5">
            <button
              type="button"
              onClick={onOpenContext}
              title={`${t("chat.contextTitle")} · ${
                hasConversation ? `${usedPct.toFixed(1)}%` : "—"
              }`}
              aria-label={t("chat.contextTitle")}
              className="hidden shrink-0 items-center rounded p-0.5 transition hover:bg-white/[0.06] sm:inline-flex"
            >
              <ContextRing pct={hasConversation ? usedPct : 0} size={12} />
            </button>
            {pending ? (
              !input.trim() ? (
                <button
                  type="button"
                  onClick={onStop}
                  title={t("chat.stop")}
                  aria-label={t("chat.stop")}
                  className="flex h-7 w-7 shrink-0 cursor-pointer items-center justify-center rounded-full bg-accent text-ink-950 shadow-[var(--shadow-accent)] transition hover:bg-accent-soft active:scale-95"
                >
                  <Square className="h-3 w-3 fill-current" />
                </button>
              ) : (
                <div className="flex items-center gap-1">
                  {hasConversation ? (
                    <button
                      type="button"
                      onClick={() => void onInterject()}
                      title={t("chat.interjectHint")}
                      aria-label={t("chat.interjectAction")}
                      className="flex h-7 w-7 shrink-0 cursor-pointer items-center justify-center rounded-full border border-line text-slate-400 transition hover:border-line-strong hover:bg-white/[0.05] hover:text-slate-100 active:scale-95"
                    >
                      <MessageSquarePlus className="h-3.5 w-3.5" />
                    </button>
                  ) : null}
                  <button
                    type="button"
                    onClick={onSend}
                    title={t("chat.queueAction")}
                    aria-label={t("chat.queueAction")}
                    className="flex h-7 w-7 shrink-0 cursor-pointer items-center justify-center rounded-full bg-accent text-ink-950 shadow-[var(--shadow-accent)] transition hover:bg-accent-soft active:scale-95"
                  >
                    <ArrowUp className="h-3.5 w-3.5" />
                  </button>
                </div>
              )
            ) : (
              <button
                type="button"
                onClick={onSendPlain}
                disabled={
                  (!input.trim() && !activeMode && attachments.length === 0) ||
                  uploadingAttachments ||
                  blockedByVision ||
                  runPending
                }
                title={t("chat.send")}
                aria-label={t("chat.send")}
                className="flex h-7 w-7 shrink-0 cursor-pointer items-center justify-center rounded-full bg-accent text-ink-950 shadow-[var(--shadow-accent)] transition hover:bg-accent-soft active:scale-95 disabled:cursor-not-allowed disabled:opacity-40 disabled:shadow-none"
              >
                <ArrowUp className="h-3.5 w-3.5" />
              </button>
            )}
          </div>
        </div>
      </div>
      <div className="mt-1.5 flex items-center justify-between gap-2 px-1">
        <ApprovalModeControl />
        {onToggleIsolation ? (
          <button
            type="button"
            onClick={onToggleIsolation}
            aria-pressed={Boolean(requireIsolation)}
            aria-label={t("chat.isolationToggle")}
            title={requireIsolation ? t("chat.isolationOn") : t("chat.isolationOff")}
            data-testid="isolation-toggle"
            className={cn(
              "flex h-6 shrink-0 items-center gap-1 rounded-md px-1.5 text-micro transition",
              requireIsolation
                ? "border border-accent/40 bg-accent/12 text-accent"
                : "text-slate-500 hover:bg-black/[0.05] dark:hover:bg-white/[0.06] hover:text-slate-200",
            )}
          >
            <Container className="h-3 w-3 shrink-0" />
            <span className="truncate">{t("chat.isolationToggle")}</span>
          </button>
        ) : null}
      </div>
      {previewAtt ? (
        <div
          data-testid="composer-image-lightbox"
          onClick={() => setPreviewAtt(null)}
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 p-6 backdrop-blur-xs"
        >
          <button
            type="button"
            data-testid="composer-image-lightbox-close"
            aria-label={t("chat.imagePreviewClose")}
            onClick={() => setPreviewAtt(null)}
            className="absolute right-5 top-5 flex h-9 w-9 items-center justify-center rounded-full bg-white/10 text-white transition hover:bg-white/20"
          >
            <X className="h-5 w-5" />
          </button>
          <img
            src={previewAtt.src}
            alt={previewAtt.name}
            onClick={(event) => event.stopPropagation()}
            className="max-h-[85vh] max-w-[90vw] rounded-xl border border-white/15 object-contain shadow-2xl"
          />
        </div>
      ) : null}
    </div>
  );
}
