import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type Dispatch,
  type RefObject,
  type SetStateAction,
} from "react";
import { createPortal } from "react-dom";
import {
  AlertTriangle,
  ArrowUp,
  Check,
  ChevronDown,
  ChevronRight,
  Clock3,
  Container,
  Eye,
  EyeOff,
  FileCode2,
  Info,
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

/** 思考深度侧边子菜单卡片宽度与视口边距常量 */
const THINKING_SUBMENU_WIDTH = 176;
const THINKING_SUBMENU_GAP = 6;
const THINKING_SUBMENU_PAD = 8;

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
  const [submenuKey, setSubmenuKey] = useState<string | null>(null);
  const [submenuPos, setSubmenuPos] = useState<{
    top: number;
    left: number;
    side: "left" | "right";
  } | null>(null);
  const [thinkingOverrides, setThinkingOverrides] = useState<Record<string, ThinkingLevel>>({});
  const [dragOver, setDragOver] = useState(false);
  const [previewAtt, setPreviewAtt] = useState<{ src: string; name: string } | null>(null);
  const imageInputRef = useRef<HTMLInputElement | null>(null);
  const modelPickerRef = useRef<HTMLDivElement | null>(null);
  const modelPopoverRef = useRef<HTMLDivElement | null>(null);
  const modelListScrollRef = useRef<HTMLDivElement | null>(null);
  const thinkingSubmenuRef = useRef<HTMLDivElement | null>(null);
  const modelRowRefs = useRef<Record<string, HTMLDivElement | null>>({});
  const submenuCloseTimerRef = useRef<number | null>(null);
  const modelSearchInputRef = useRef<HTMLInputElement | null>(null);

  const cancelSubmenuClose = useCallback(() => {
    if (submenuCloseTimerRef.current !== null) {
      window.clearTimeout(submenuCloseTimerRef.current);
      submenuCloseTimerRef.current = null;
    }
  }, []);

  const closeSubmenuNow = useCallback(() => {
    cancelSubmenuClose();
    setSubmenuKey(null);
    setSubmenuPos(null);
  }, [cancelSubmenuClose]);

  const scheduleSubmenuClose = useCallback(() => {
    cancelSubmenuClose();
    submenuCloseTimerRef.current = window.setTimeout(() => {
      submenuCloseTimerRef.current = null;
      setSubmenuKey(null);
      setSubmenuPos(null);
    }, 150);
  }, [cancelSubmenuClose]);

  useEffect(() => {
    setThinkingOverrides({});
  }, [registryGroups, activeProfileId, modelLabel, thinkingLevel, conversationId]);

  useEffect(() => {
    return () => {
      if (deleteArmedTimeoutRef.current) {
        window.clearTimeout(deleteArmedTimeoutRef.current);
      }
      if (submenuCloseTimerRef.current !== null) {
        window.clearTimeout(submenuCloseTimerRef.current);
      }
    };
  }, []);

  useEffect(() => {
    if (!modelPickerOpen) {
      setModelSearch("");
      setModelCursor(0);
      setManagingVisibility(false);
      closeSubmenuNow();
      return;
    }
    const focusTimer = window.setTimeout(() => {
      modelSearchInputRef.current?.focus();
    }, 0);
    const onPointerDown = (event: MouseEvent) => {
      const target = event.target as HTMLElement | null;
      if (!target) return;
      if (modelPickerRef.current?.contains(target)) return;
      if (thinkingSubmenuRef.current?.contains(target)) return;
      setModelPickerOpen(false);
    };
    window.addEventListener("mousedown", onPointerDown);
    return () => {
      window.clearTimeout(focusTimer);
      window.removeEventListener("mousedown", onPointerDown);
    };
  }, [modelPickerOpen, closeSubmenuNow]);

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

  /** 解析模型真实支持的思考深度列表与当前有效档位 */
  const resolveModelThinkingMeta = useCallback(
    (group: RegisteredProviderGroupView, model: RegisteredModelView) => {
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
      const effectiveModelThinking: ThinkingLevel = modelLevels.includes(rawModelThinking)
        ? rawModelThinking
        : (modelLevels[0] ?? "off");
      const hasAdjustableThinking = modelLevels.length > 1;
      const isFixedReasoning =
        modelLevels.length === 1 &&
        (modelLevels[0] !== "off" || Boolean(model.is_reasoning));
      return {
        modelKey,
        isCurrent,
        modelLevels,
        effectiveModelThinking,
        hasAdjustableThinking,
        isFixedReasoning,
      };
    },
    [thinkingOverrides, activeProfileId, modelLabel, activeThinking],
  );

  const computeSubmenuPosition = useCallback(
    (targetKey: string, levelsCount = 4) => {
      const popoverEl = modelPopoverRef.current;
      const rowEl = modelRowRefs.current[targetKey];
      if (!popoverEl || !rowEl) return null;

      const popoverRect = popoverEl.getBoundingClientRect();
      const rowRect = rowEl.getBoundingClientRect();
      const vw = typeof window !== "undefined" ? window.innerWidth : 1024;
      const vh = typeof window !== "undefined" ? window.innerHeight : 768;

      const rightSpace = vw - popoverRect.right;
      const leftSpace = popoverRect.left;
      const needed = THINKING_SUBMENU_WIDTH + THINKING_SUBMENU_GAP + THINKING_SUBMENU_PAD;

      let side: "left" | "right" = "right";
      let left = popoverRect.right + THINKING_SUBMENU_GAP;
      if (rightSpace >= needed) {
        side = "right";
        left = popoverRect.right + THINKING_SUBMENU_GAP;
      } else if (leftSpace >= needed) {
        side = "left";
        left = popoverRect.left - THINKING_SUBMENU_GAP - THINKING_SUBMENU_WIDTH;
      } else {
        side = rightSpace >= leftSpace ? "right" : "left";
        left = Math.max(
          THINKING_SUBMENU_PAD,
          Math.min(vw - THINKING_SUBMENU_WIDTH - THINKING_SUBMENU_PAD, popoverRect.right + THINKING_SUBMENU_GAP),
        );
      }

      const measuredHeight =
        thinkingSubmenuRef.current?.getBoundingClientRect().height || 42 + levelsCount * 34;
      const rawTop = rowRect.top - 8;
      const maxTop = Math.max(THINKING_SUBMENU_PAD, vh - measuredHeight - THINKING_SUBMENU_PAD);
      const top = Math.max(THINKING_SUBMENU_PAD, Math.min(maxTop, rawTop));

      return { top, left, side };
    },
    [],
  );

  const openSubmenu = useCallback(
    (targetKey: string, levelsCount = 4) => {
      cancelSubmenuClose();
      setSubmenuKey(targetKey);
      const pos = computeSubmenuPosition(targetKey, levelsCount);
      if (pos) setSubmenuPos(pos);
    },
    [cancelSubmenuClose, computeSubmenuPosition],
  );

  const activeSubmenuOption = useMemo(() => {
    if (!submenuKey || managingVisibility) return null;
    for (const opt of flatOptions) {
      const meta = resolveModelThinkingMeta(opt.group, opt.model);
      if (meta.modelKey === submenuKey && meta.hasAdjustableThinking) {
        return { ...opt, ...meta };
      }
    }
    return null;
  }, [submenuKey, managingVisibility, flatOptions, resolveModelThinkingMeta]);

  useEffect(() => {
    if (managingVisibility) {
      closeSubmenuNow();
    }
  }, [managingVisibility, closeSubmenuNow]);

  useEffect(() => {
    closeSubmenuNow();
  }, [modelSearch, closeSubmenuNow]);

  useLayoutEffect(() => {
    if (!modelPickerOpen || !activeSubmenuOption) return;
    const pos = computeSubmenuPosition(
      activeSubmenuOption.modelKey,
      activeSubmenuOption.modelLevels.length,
    );
    if (pos) setSubmenuPos(pos);
  }, [modelPickerOpen, activeSubmenuOption, computeSubmenuPosition]);

  useEffect(() => {
    if (!modelPickerOpen || !activeSubmenuOption) return;
    const syncPosition = () => {
      const listEl = modelListScrollRef.current;
      const rowEl = modelRowRefs.current[activeSubmenuOption.modelKey];
      if (listEl && rowEl) {
        const listRect = listEl.getBoundingClientRect();
        const rowRect = rowEl.getBoundingClientRect();
        // 锚点行滚出可视列表范围时收起侧边子菜单，防止浮层脱节
        if (
          listRect.height > 0 &&
          rowRect.height > 0 &&
          (rowRect.bottom <= listRect.top || rowRect.top >= listRect.bottom)
        ) {
          closeSubmenuNow();
          return;
        }
      }
      const pos = computeSubmenuPosition(
        activeSubmenuOption.modelKey,
        activeSubmenuOption.modelLevels.length,
      );
      if (pos) setSubmenuPos(pos);
    };
    window.addEventListener("resize", syncPosition);
    return () => window.removeEventListener("resize", syncPosition);
  }, [modelPickerOpen, activeSubmenuOption, computeSubmenuPosition, closeSubmenuNow]);

  const pickModelOption = useCallback(
    (group: RegisteredProviderGroupView, model: RegisteredModelView) => {
      closeSubmenuNow();
      setModelPickerOpen(false);
      if (onSelectModel) {
        const { effectiveModelThinking } = resolveModelThinkingMeta(group, model);
        onSelectModel(group.profile_id, group.provider, model.model_id, effectiveModelThinking);
      } else {
        onOpenModelSettings();
      }
    },
    [onSelectModel, onOpenModelSettings, resolveModelThinkingMeta, closeSubmenuNow],
  );

  // 下拉框打开期间统一在 window 捕获键盘操作，确保焦点在搜索框或列表内都能稳定响应。
  useEffect(() => {
    if (!modelPickerOpen) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.isComposing) return;
      if (event.key === "Escape") {
        event.preventDefault();
        closeSubmenuNow();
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
        closeSubmenuNow();
        setModelCursor((idx) => (idx + 1) % flatOptions.length);
        return;
      }
      if (event.key === "ArrowUp" && flatOptions.length > 0) {
        event.preventDefault();
        closeSubmenuNow();
        setModelCursor((idx) => (idx - 1 + flatOptions.length) % flatOptions.length);
        return;
      }
      if (event.key === "ArrowRight" && !managingVisibility && flatOptions.length > 0) {
        const searchEl = modelSearchInputRef.current;
        const atInputEnd =
          !searchEl ||
          document.activeElement !== searchEl ||
          searchEl.selectionStart === searchEl.value.length;
        const currentOpt = flatOptions[modelCursor];
        if (atInputEnd && currentOpt) {
          const meta = resolveModelThinkingMeta(currentOpt.group, currentOpt.model);
          if (meta.hasAdjustableThinking) {
            event.preventDefault();
            openSubmenu(meta.modelKey, meta.modelLevels.length);
          }
        }
        return;
      }
      if (event.key === "ArrowLeft" && submenuKey) {
        event.preventDefault();
        closeSubmenuNow();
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
  }, [
    modelPickerOpen,
    flatOptions,
    modelCursor,
    managingVisibility,
    submenuKey,
    pickModelOption,
    cycleActiveThinkingLevel,
    resolveModelThinkingMeta,
    openSubmenu,
    closeSubmenuNow,
  ]);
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
    <div className="shrink-0 border-t border-line p-2.5">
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
                  className="h-full w-full cursor-pointer overflow-hidden rounded-lg border border-line bg-[var(--surface-hover)] transition hover:border-accent/60"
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
                    className="absolute -right-1 -top-1 flex h-4 w-4 cursor-pointer items-center justify-center rounded-full border border-ink-950 bg-black/80 text-white opacity-95 transition hover:bg-rose"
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
          className="mb-2 flex items-center gap-1.5 rounded-lg border border-amber/35 bg-amber/10 px-2.5 py-1 text-micro text-amber"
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
          "relative rounded-lg border bg-[var(--surface-input)] p-2 transition-[border-color,box-shadow] duration-150 focus-within:border-accent/60 focus-within:ring-2 focus-within:ring-accent/15",
          dragOver ? "border-accent ring-2 ring-accent/25" : "border-[var(--line-input)]",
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
            className="float-surface absolute bottom-full left-0 right-0 z-20 mb-1.5 max-h-64 overflow-y-auto rounded-lg border border-line-strong p-1"
          >
            <div className="px-1.5 pb-1 text-micro font-medium text-slate-500">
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
                        "flex items-center rounded-md transition hover:bg-[var(--surface-hover)]",
                        index === menuIndex && "bg-[var(--surface-active)]",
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
                      "flex w-full items-center gap-2 rounded-md px-1.5 py-1 text-left transition hover:bg-[var(--surface-hover)]",
                      index === menuIndex && "bg-[var(--surface-active)]",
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
              <p className="px-1.5 pb-0.5 pt-1 text-micro text-slate-600">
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
                className="flex items-center gap-1.5 rounded-md border border-line bg-[var(--surface-sunken)] px-1.5 py-1 text-micro text-slate-400"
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
          <div className="mb-1 flex items-center justify-center rounded-lg border border-dashed border-accent/60 bg-accent/10 py-1 text-micro font-medium text-accent">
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
                "inline-flex shrink-0 items-center gap-1.5 rounded-md px-2 py-0.5 font-mono text-micro select-none transition mt-0.5",
                deleteArmed
                  ? "border border-rose/60 bg-rose/20 text-rose dark:text-rose ring-1 ring-rose/30 scale-95"
                  : activeMode.type === "plan"
                    ? "border border-accent/40 bg-accent/15 text-accent font-medium"
                    : activeMode.type === "goal"
                      ? "border border-amber/40 bg-amber/15 text-amber font-medium"
                      : "border border-violet/40 bg-violet/15 text-violet font-medium",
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
              "text-slate-200 placeholder:text-slate-500",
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
              className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg text-slate-500 transition hover:bg-[var(--surface-active)] hover:text-slate-200"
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
                "flex h-7 min-w-0 max-w-full cursor-pointer items-center gap-1.5 rounded-md px-2 font-mono text-micro transition-colors duration-150",
                modelPickerOpen
                  ? "bg-accent/12 text-accent"
                  : "text-slate-400 hover:bg-[var(--surface-hover)] hover:text-slate-200",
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
              ref={modelPopoverRef}
              data-testid="composer-model-picker-popover"
              className="float-surface popover-enter absolute inset-x-0 bottom-full z-30 mb-2 overflow-hidden rounded-xl border border-line-strong"
            >
                  <div className="space-y-2 border-b border-line px-3 py-2">
                    <div className="flex items-center justify-between gap-2">
                      <span className="min-w-0 truncate text-ui font-medium text-slate-300">
                        {t("chat.modelSelectTitle")}
                      </span>
                      <div className="flex shrink-0 items-center gap-1">
                        {onToggleModelVisibility ? (
                          <button
                            type="button"
                            data-testid="composer-model-manage-visibility-btn"
                            onClick={() => setManagingVisibility((prev) => !prev)}
                            title={t("chat.modelToggleVisible")}
                            className={cn(
                              "inline-flex cursor-pointer items-center gap-1 whitespace-nowrap rounded-md px-1.5 py-1 text-micro transition-colors duration-150",
                              managingVisibility
                                ? "bg-accent/12 text-accent"
                                : "text-slate-400 hover:bg-[var(--surface-hover)] hover:text-slate-200",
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
                            className="inline-flex cursor-pointer items-center gap-1 whitespace-nowrap rounded-md px-1.5 py-1 text-micro text-slate-400 transition-colors duration-150 hover:bg-[var(--surface-hover)] hover:text-slate-200 disabled:opacity-50"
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
                      <Search className="pointer-events-none absolute left-2.5 h-3.5 w-3.5 text-slate-500" />
                      <input
                        ref={modelSearchInputRef}
                        type="text"
                        data-testid="composer-model-search"
                        value={modelSearch}
                        onChange={(event) => setModelSearch(event.target.value)}
                        placeholder={t("chat.modelSearchPlaceholder")}
                        className="h-7 w-full rounded-md border border-[var(--line-input)] bg-[var(--surface-input)] pl-7 pr-7 text-ui text-slate-200 placeholder:text-slate-500 outline-none transition-[border-color] duration-150 focus:border-accent/60"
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

                  <div
                    ref={modelListScrollRef}
                    onScroll={() => {
                      if (!activeSubmenuOption) return;
                      const listEl = modelListScrollRef.current;
                      const rowEl = modelRowRefs.current[activeSubmenuOption.modelKey];
                      if (listEl && rowEl) {
                        const listRect = listEl.getBoundingClientRect();
                        const rowRect = rowEl.getBoundingClientRect();
                        if (
                          listRect.height > 0 &&
                          rowRect.height > 0 &&
                          (rowRect.bottom <= listRect.top || rowRect.top >= listRect.bottom)
                        ) {
                          closeSubmenuNow();
                          return;
                        }
                      }
                      const pos = computeSubmenuPosition(
                        activeSubmenuOption.modelKey,
                        activeSubmenuOption.modelLevels.length,
                      );
                      if (pos) setSubmenuPos(pos);
                    }}
                    className="max-h-80 overflow-y-auto px-1.5 py-1.5"
                  >
                    {filteredGroups.length > 0 ? (
                      filteredGroups.map((group) => {
                        const groupVisible =
                          !group.hidden_in_picker &&
                          group.models.some((m) => m.visible_in_picker !== false);
                        return (
                          <div key={group.profile_id} className="mb-2 last:mb-0">
                            {/* 分组标题：供应商名 + 协议，保持轻量低噪音 */}
                            <div className="flex items-center gap-2 px-2 pb-1">
                              <span
                                className={cn(
                                  "h-1.5 w-1.5 shrink-0 rounded-full",
                                  group.configured ? "bg-mint" : "bg-amber",
                                )}
                              />
                              <span className="truncate text-micro font-medium text-slate-300">
                                {group.name}
                              </span>
                              <span className="font-mono text-micro text-slate-500">
                                {group.protocol || "openai"}
                              </span>
                              {group.source === "env" ? (
                                <span className="font-mono text-micro text-mint">
                                  {t("ai.envSourceBadge")}
                                </span>
                              ) : null}
                              {group.live_synced ? (
                                <span className="font-mono text-micro text-accent">
                                  {t("chat.modelLiveBadge")}
                                </span>
                              ) : null}
                              <div className="ml-auto flex shrink-0 items-center gap-1.5">
                                {group.api_key_hint ? (
                                  <span className="font-mono text-micro text-slate-500">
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
                                        ? "border-line/80 bg-[var(--surface-hover)] text-slate-300 hover:border-accent/40 hover:text-accent"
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

                            <div className="mt-0.5 space-y-0.5">
                              {group.models.map((model) => {
                                const flatIdx = flatOptions.findIndex(
                                  (opt) =>
                                    opt.group.profile_id === group.profile_id &&
                                    opt.model.model_id === model.model_id,
                                );
                                const isFocused = flatIdx === modelCursor && flatIdx >= 0;
                                const ctxBadge = formatContextWindowBadge(model.context_window);
                                const isModelHidden = model.visible_in_picker === false;
                                const {
                                  modelKey,
                                  isCurrent,
                                  modelLevels,
                                  effectiveModelThinking,
                                  hasAdjustableThinking,
                                  isFixedReasoning,
                                } = resolveModelThinkingMeta(group, model);
                                const isSubmenuOpen =
                                  !managingVisibility &&
                                  hasAdjustableThinking &&
                                  submenuKey === modelKey;
                                return (
                                  <div
                                    key={`${group.profile_id}-${model.model_id}`}
                                    ref={(el) => {
                                      modelRowRefs.current[modelKey] = el;
                                    }}
                                    data-testid={`picker-row-${group.profile_id}-${model.model_id}`}
                                    onMouseEnter={() => {
                                      if (flatIdx >= 0) setModelCursor(flatIdx);
                                      if (hasAdjustableThinking && !managingVisibility) {
                                        openSubmenu(modelKey, modelLevels.length);
                                      } else {
                                        closeSubmenuNow();
                                      }
                                    }}
                                    onMouseLeave={() => {
                                      if (hasAdjustableThinking && !managingVisibility) {
                                        scheduleSubmenuClose();
                                      }
                                    }}
                                    className={cn(
                                      "flex items-center gap-1.5 rounded-lg px-2 py-1.5 transition-colors duration-150",
                                      isModelHidden && "opacity-50",
                                      isSubmenuOpen
                                        ? "bg-[var(--surface-hover)]"
                                        : isCurrent
                                          ? "bg-accent/[0.08]"
                                          : isFocused
                                            ? "bg-[var(--surface-active)]"
                                            : "hover:bg-[var(--surface-hover)]",
                                    )}
                                  >
                                    <button
                                      type="button"
                                      data-testid={`picker-model-${group.profile_id}-${model.model_id}`}
                                      onClick={() => pickModelOption(group, model)}
                                      className="flex min-w-0 flex-1 cursor-pointer items-center gap-2 text-left"
                                    >
                                      <Sparkles
                                        className={cn(
                                          "h-3.5 w-3.5 shrink-0",
                                          isCurrent || model.is_reasoning
                                            ? "text-accent"
                                            : "text-slate-400",
                                        )}
                                      />
                                      <span className="flex min-w-0 flex-1 items-baseline gap-2">
                                        <span
                                          className={cn(
                                            "truncate font-mono text-meta leading-snug",
                                            isCurrent ? "font-medium text-accent" : "text-slate-200",
                                          )}
                                        >
                                          {model.model_id}
                                        </span>
                                        {!managingVisibility && hasAdjustableThinking ? (
                                          <span
                                            data-testid={`picker-thinking-inline-${group.profile_id}-${model.model_id}`}
                                            className="shrink-0 text-micro text-slate-400"
                                          >
                                            {t(thinkingLevelLabelKey(effectiveModelThinking))}
                                          </span>
                                        ) : !managingVisibility && isFixedReasoning ? (
                                          <span
                                            data-testid={`picker-thinking-fixed-${group.profile_id}-${model.model_id}`}
                                            title={t("chat.thinkingFixedTooltip", {
                                              level: t(
                                                thinkingLevelLabelKey(effectiveModelThinking),
                                              ),
                                            })}
                                            className="inline-flex shrink-0 items-center gap-1 text-micro text-slate-400"
                                          >
                                            <span>
                                              {t(thinkingLevelLabelKey(effectiveModelThinking))}
                                            </span>
                                            <Lock className="h-2.5 w-2.5 shrink-0" />
                                          </span>
                                        ) : null}
                                      </span>
                                      {model.supports_vision ? (
                                        <span
                                          data-testid={`picker-vision-${group.profile_id}-${model.model_id}`}
                                          title={t("ai.capVision")}
                                          className="shrink-0 text-micro text-accent-soft"
                                        >
                                          {t("ai.capVision")}
                                        </span>
                                      ) : null}
                                      {ctxBadge ? (
                                        <span className="shrink-0 tabular-nums text-micro text-slate-500">
                                          {ctxBadge}
                                        </span>
                                      ) : null}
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
                                            : "border-line/70 bg-[var(--surface-sunken)] text-slate-300 hover:border-accent/40 hover:text-accent",
                                        )}
                                      >
                                        {isModelHidden ? (
                                          <EyeOff className="h-3 w-3" />
                                        ) : (
                                          <Eye className="h-3 w-3" />
                                        )}
                                      </button>
                                    ) : hasAdjustableThinking ? (
                                      <div className="flex shrink-0 items-center gap-1">
                                        {isCurrent ? (
                                          <Check
                                            data-testid={`picker-current-check-${group.profile_id}-${model.model_id}`}
                                            className="h-3.5 w-3.5 shrink-0 text-accent"
                                            aria-hidden="true"
                                          />
                                        ) : null}
                                        <button
                                          type="button"
                                          data-testid={`picker-thinking-toggle-${group.profile_id}-${model.model_id}`}
                                          onClick={(event) => {
                                            event.stopPropagation();
                                            openSubmenu(modelKey, modelLevels.length);
                                          }}
                                          aria-expanded={isSubmenuOpen}
                                          aria-haspopup="menu"
                                          title={t("chat.thinkingTooltip", {
                                            level: t(thinkingLevelLabelKey(effectiveModelThinking)),
                                          })}
                                          className={cn(
                                            "inline-flex h-6 w-6 cursor-pointer items-center justify-center rounded-md transition-colors duration-150",
                                            isSubmenuOpen
                                              ? "bg-[var(--surface-active)] text-slate-100"
                                              : "text-slate-400 hover:bg-[var(--surface-active)] hover:text-slate-200",
                                          )}
                                        >
                                          <ChevronRight className="h-3.5 w-3.5" />
                                        </button>
                                      </div>
                                    ) : isCurrent ? (
                                      <Check
                                        data-testid={`picker-current-check-${group.profile_id}-${model.model_id}`}
                                        className="h-3.5 w-3.5 shrink-0 text-accent"
                                        aria-hidden="true"
                                      />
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
                            className="inline-flex items-center gap-1 rounded-md border border-accent/35 bg-accent/10 px-2 py-0.5 text-micro text-accent transition hover:bg-accent/20"
                          >
                            <Eye className="h-3 w-3" />
                            <span>{t("chat.modelManageVisibility")}</span>
                          </button>
                        ) : null}
                      </div>
                    )}
                  </div>

                  <div className="flex items-center justify-between gap-2 border-t border-line/70 bg-[var(--surface-sunken)] p-1.5">
                    <button
                      type="button"
                      data-testid="composer-open-model-settings"
                      onClick={() => {
                        closeSubmenuNow();
                        setModelPickerOpen(false);
                        onOpenModelSettings();
                      }}
                      className="flex items-center gap-1.5 whitespace-nowrap rounded-lg px-2 py-1 text-left text-micro text-slate-300 transition hover:bg-[var(--surface-active)] hover:text-slate-100"
                    >
                      <Settings2 className="h-3.5 w-3.5 shrink-0 text-slate-400" />
                      <span>{t("chat.modelManagePlans")}</span>
                    </button>
                  </div>
            </div>
          ) : null}

          {modelPickerOpen &&
          !managingVisibility &&
          activeSubmenuOption &&
          submenuPos &&
          typeof document !== "undefined"
            ? createPortal(
                <div
                  ref={thinkingSubmenuRef}
                  data-testid="composer-thinking-submenu"
                  role="menu"
                  aria-label={t("chat.thinkingDepthTitle")}
                  onMouseEnter={cancelSubmenuClose}
                  onMouseLeave={scheduleSubmenuClose}
                  style={{ top: `${submenuPos.top}px`, left: `${submenuPos.left}px` }}
                  className="float-surface popover-enter fixed z-50 w-[176px] rounded-xl border border-line-strong p-1.5"
                >
                  {/* 透明鼠标过渡桥：防止斜向或水平跨过主/子菜单缝隙时误关闭 */}
                  <div
                    aria-hidden="true"
                    className={cn(
                      "absolute inset-y-0 w-3",
                      submenuPos.side === "right" ? "-left-3" : "-right-3",
                    )}
                  />
                  <div className="flex items-center justify-between px-2.5 py-1.5">
                    <span className="text-micro font-medium text-slate-400">
                      {t("chat.thinkingDepthTitle")}
                    </span>
                    <span
                      title={t("chat.thinkingDepthHint")}
                      aria-label={t("chat.thinkingDepthHint")}
                      className="inline-flex text-slate-400 hover:text-slate-200"
                    >
                      <Info className="h-3.5 w-3.5" />
                    </span>
                  </div>
                  <div className="mt-0.5 space-y-0.5">
                    {activeSubmenuOption.modelLevels.map((lvl) => {
                      const {
                        group,
                        model,
                        modelKey,
                        isCurrent,
                        effectiveModelThinking,
                      } = activeSubmenuOption;
                      const selected = effectiveModelThinking === lvl;
                      return (
                        <button
                          key={lvl}
                          type="button"
                          role="menuitemradio"
                          aria-checked={selected}
                          aria-pressed={selected}
                          data-testid={`picker-thinking-${group.profile_id}-${model.model_id}-${lvl}`}
                          onClick={(event) => {
                            event.stopPropagation();
                            setThinkingOverrides((prev) => ({
                              ...prev,
                              [modelKey]: lvl,
                            }));
                            if (isCurrent) {
                              if (onSelectModelThinkingLevel) {
                                onSelectModelThinkingLevel(
                                  group.profile_id,
                                  group.provider,
                                  model.model_id,
                                  lvl,
                                  true,
                                );
                              } else {
                                onSelectThinkingLevel?.(lvl);
                              }
                            } else if (onSelectModel) {
                              onSelectModel(group.profile_id, group.provider, model.model_id, lvl);
                            } else {
                              onSelectModelThinkingLevel?.(
                                group.profile_id,
                                group.provider,
                                model.model_id,
                                lvl,
                                false,
                              );
                            }
                            closeSubmenuNow();
                            setModelPickerOpen(false);
                          }}
                          className={cn(
                            "flex w-full cursor-pointer items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 text-left text-meta transition-colors duration-150",
                            selected
                              ? "font-medium text-slate-100 hover:bg-[var(--surface-hover)]"
                              : "text-slate-300 hover:bg-[var(--surface-hover)] hover:text-slate-100",
                          )}
                        >
                          <span>{t(thinkingLevelLabelKey(lvl))}</span>
                          {selected ? (
                            <Check className="h-3.5 w-3.5 shrink-0 text-slate-200" aria-hidden="true" />
                          ) : null}
                        </button>
                      );
                    })}
                  </div>
                </div>,
                document.body,
              )
            : null}

          <div className="flex shrink-0 items-center gap-1.5">
            <button
              type="button"
              onClick={onOpenContext}
              title={`${t("chat.contextTitle")} · ${
                hasConversation ? `${usedPct.toFixed(1)}%` : "—"
              }`}
              aria-label={t("chat.contextTitle")}
              className="hidden shrink-0 items-center rounded p-0.5 transition hover:bg-[var(--surface-active)] sm:inline-flex"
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
                  className="flex h-7 w-7 shrink-0 cursor-pointer items-center justify-center rounded-full bg-[var(--accent-solid)] text-white transition-[background-color,transform] duration-150 hover:bg-[var(--accent-solid-hover)] active:scale-95"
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
                      className="flex h-7 w-7 shrink-0 cursor-pointer items-center justify-center rounded-full border border-line text-slate-400 transition hover:border-line-strong hover:bg-[var(--surface-hover)] hover:text-slate-100 active:scale-95"
                    >
                      <MessageSquarePlus className="h-3.5 w-3.5" />
                    </button>
                  ) : null}
                  <button
                    type="button"
                    onClick={onSend}
                    title={t("chat.queueAction")}
                    aria-label={t("chat.queueAction")}
                    className="flex h-7 w-7 shrink-0 cursor-pointer items-center justify-center rounded-full bg-[var(--accent-solid)] text-white transition-[background-color,transform] duration-150 hover:bg-[var(--accent-solid-hover)] active:scale-95"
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
                className="flex h-7 w-7 shrink-0 cursor-pointer items-center justify-center rounded-full bg-[var(--accent-solid)] text-white transition-[background-color,transform,opacity] duration-150 hover:bg-[var(--accent-solid-hover)] active:scale-95 disabled:cursor-not-allowed disabled:opacity-40"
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
              "flex h-6 shrink-0 cursor-pointer items-center gap-1 rounded-md px-1.5 text-micro transition-colors duration-150",
              requireIsolation
                ? "bg-accent/12 text-accent"
                : "text-slate-500 hover:bg-[var(--surface-active)] hover:text-slate-200",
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
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 p-6"
        >
          <button
            type="button"
            data-testid="composer-image-lightbox-close"
            aria-label={t("chat.imagePreviewClose")}
            onClick={() => setPreviewAtt(null)}
            className="absolute right-5 top-5 flex h-9 w-9 cursor-pointer items-center justify-center rounded-full bg-white/10 text-white transition-colors duration-150 hover:bg-white/20"
          >
            <X className="h-5 w-5" />
          </button>
          <img
            src={previewAtt.src}
            alt={previewAtt.name}
            onClick={(event) => event.stopPropagation()}
            className="max-h-[85vh] max-w-[90vw] rounded-lg border border-white/15 object-contain shadow-2xl"
          />
        </div>
      ) : null}
    </div>
  );
}
