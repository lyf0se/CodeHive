import { useEffect, useMemo, useRef, useState, type Dispatch, type RefObject, type SetStateAction } from "react";
import {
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
import type {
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
  pending,
  hasIndex,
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
  onRefreshModels,
  refreshingModels = false,
  onToggleModelVisibility,
  updatingVisibility = false,
  onOpenContext,
  onOpenModelSettings,
  activeMode,
  onClearMode,
}: {
  input: string;
  /** 输入框 ref（编排层持有：草稿预填焦点 / 插入命令后抢焦点都用到）。 */
  composerRef: RefObject<HTMLTextAreaElement | null>;
  /** 输入变化：编排层统一负责 setInput 与斜杠 / @ 菜单探测。 */
  onInputChange: (value: string, caret: number) => void;
  pending: boolean;
  hasIndex: boolean;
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
  /** 快速切换思考强度 */
  onSelectThinkingLevel?: (level: ThinkingLevel) => void;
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
  const modelPickerRef = useRef<HTMLDivElement | null>(null);
  const modelSearchInputRef = useRef<HTMLInputElement | null>(null);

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
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setModelPickerOpen(false);
      }
    };
    window.addEventListener("mousedown", onPointerDown);
    window.addEventListener("keydown", onKeyDown);
    return () => {
      window.clearTimeout(focusTimer);
      window.removeEventListener("mousedown", onPointerDown);
      window.removeEventListener("keydown", onKeyDown);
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
            thinking_level: isReasoning ? fallbackThinking : "off",
            context_window: profile.context_window ?? 128000,
            max_output_tokens: profile.max_tokens ?? 8192,
            is_reasoning: isReasoning,
            supports_prompt_cache: false,
            supported_thinking_levels:
              profile.supported_thinking_levels ??
              (isReasoning ? ["off", "low", "medium", "high"] : ["off"]),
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

  const resolvedSupportedThinking = useMemo<ThinkingLevel[]>(() => {
    if (supportedThinkingLevels && supportedThinkingLevels.length > 0) {
      return supportedThinkingLevels;
    }
    if (modelLabel && COMPOSER_REASONING_RE.test(modelLabel)) {
      return ["off", "low", "medium", "high"];
    }
    return ["off"];
  }, [supportedThinkingLevels, modelLabel]);

  const activeThinking: ThinkingLevel = thinkingLevel ?? "off";
  const canCycleThinking =
    resolvedSupportedThinking.length > 1 && Boolean(onSelectThinkingLevel);

  const pickModelOption = (group: RegisteredProviderGroupView, model: RegisteredModelView) => {
    setModelPickerOpen(false);
    if (onSelectModel) {
      onSelectModel(group.profile_id, group.provider, model.model_id);
    } else {
      onOpenModelSettings();
    }
  };
  return (
    <div className="shrink-0 border-t border-line p-2">
      <div className="relative rounded-2xl border border-line bg-ink-950/60 p-2 transition focus-within:border-accent/35">
        {menu?.kind === "command" ? (
          <AddMenu
            open
            query={menu.query}
            scope={menu.scope ?? "slash"}
            skills={addMenuSkills}
            selectedIndex={menuIndex}
            onClose={() => setMenu(null)}
            onSelect={onInsertCommand}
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
                      onInsertCommand(item.id);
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
                if (!input.trim() && !activeMode) return;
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

            {/* 一体化模型与思考强度分段胶囊 */}
            <div
              className={cn(
                "inline-flex min-w-0 max-w-full items-center rounded-lg border p-0.5 transition",
                modelPickerOpen
                  ? "border-accent/45 bg-accent/[0.06]"
                  : "border-line/80 bg-black/[0.025] dark:bg-white/[0.03]",
              )}
            >
              <button
                type="button"
                data-testid="composer-model-picker-trigger"
                onClick={() => setModelPickerOpen((open) => !open)}
                title={t("chat.modelSelect")}
                aria-label={t("chat.modelSelect")}
                aria-expanded={modelPickerOpen}
                className={cn(
                  "flex h-6 min-w-0 items-center gap-1 rounded-md px-2 font-mono text-micro transition",
                  modelPickerOpen
                    ? "text-accent"
                    : "text-slate-300 hover:bg-black/[0.05] dark:hover:bg-white/[0.06] hover:text-slate-100",
                )}
              >
                <Sparkles className="h-2.5 w-2.5 shrink-0 text-accent" />
                <span className="max-w-[132px] truncate">
                  {modelLabel || "—"}
                </span>
                <ChevronDown
                  className={cn(
                    "h-3 w-3 shrink-0 text-slate-500 transition-transform",
                    modelPickerOpen && "rotate-180 text-accent",
                  )}
                />
              </button>

              {canCycleThinking ? (
                <>
                  <span className="mx-0.5 h-3.5 w-px shrink-0 bg-line" aria-hidden="true" />
                  <button
                    type="button"
                    data-testid="composer-thinking-cycle-btn"
                    onClick={() => {
                      if (!onSelectThinkingLevel) return;
                      const idx = resolvedSupportedThinking.indexOf(activeThinking);
                      const next =
                        resolvedSupportedThinking[(idx + 1) % resolvedSupportedThinking.length];
                      onSelectThinkingLevel(next);
                    }}
                    title={t("chat.thinkingTooltip", {
                      level: t(thinkingLevelLabelKey(activeThinking)),
                    })}
                    aria-label={t("chat.thinkingTooltip", {
                      level: t(thinkingLevelLabelKey(activeThinking)),
                    })}
                    className={cn(
                      "flex h-6 shrink-0 items-center gap-1 whitespace-nowrap rounded-md px-1.5 font-mono text-micro transition",
                      activeThinking !== "off"
                        ? "bg-accent/15 text-accent font-medium"
                        : "text-slate-400 hover:bg-black/[0.05] dark:hover:bg-white/[0.06] hover:text-slate-200",
                    )}
                  >
                    <Brain className="h-2.5 w-2.5 shrink-0" />
                    <span>{t(thinkingLevelLabelKey(activeThinking))}</span>
                  </button>
                </>
              ) : null}
            </div>
          </div>

          {modelPickerOpen ? (
            <div
              data-testid="composer-model-picker-popover"
              className="absolute inset-x-0 bottom-full z-30 mb-2 w-full max-w-sm overflow-hidden rounded-xl border border-line bg-ink-900 shadow-2xl"
            >
                  <div className="border-b border-line/70 px-2.5 py-2 space-y-1.5">
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-mono text-tiny uppercase tracking-[0.08em] text-slate-400">
                        {t("chat.modelSelectTitle")}
                      </span>
                      <div className="flex items-center gap-1.5">
                        {onToggleModelVisibility ? (
                          <button
                            type="button"
                            data-testid="composer-model-manage-visibility-btn"
                            onClick={() => setManagingVisibility((prev) => !prev)}
                            title={t("chat.modelToggleVisible")}
                            className={cn(
                              "inline-flex items-center gap-1 rounded-md border px-1.5 py-0.5 font-mono text-[10px] transition",
                              managingVisibility
                                ? "border-accent/45 bg-accent/15 text-accent"
                                : "border-line bg-white/[0.03] text-slate-300 hover:border-accent/40 hover:text-accent",
                            )}
                          >
                            <Eye className="h-2.5 w-2.5" />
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
                            className="inline-flex items-center gap-1 rounded-md border border-line bg-white/[0.03] px-1.5 py-0.5 font-mono text-[10px] text-slate-300 transition hover:border-accent/40 hover:text-accent disabled:opacity-50"
                          >
                            <RefreshCw
                              className={cn(
                                "h-2.5 w-2.5",
                                refreshingModels && "animate-spin text-accent",
                              )}
                            />
                            <span>
                              {refreshingModels ? t("chat.modelRefreshing") : t("chat.modelRefresh")}
                            </span>
                          </button>
                        ) : null}
                        {filteredGroups.length > 0 ? (
                          <span className="font-mono text-[10px] text-slate-500">
                            {filteredGroups.length}
                          </span>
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
                        onKeyDown={(event) => {
                          if (event.key === "ArrowDown" && flatOptions.length > 0) {
                            event.preventDefault();
                            setModelCursor((idx) => (idx + 1) % flatOptions.length);
                          } else if (event.key === "ArrowUp" && flatOptions.length > 0) {
                            event.preventDefault();
                            setModelCursor(
                              (idx) => (idx - 1 + flatOptions.length) % flatOptions.length,
                            );
                          } else if (event.key === "Enter" && flatOptions.length > 0) {
                            event.preventDefault();
                            const picked = flatOptions[modelCursor] ?? flatOptions[0];
                            if (picked) pickModelOption(picked.group, picked.model);
                          } else if (event.key === "Escape") {
                            event.preventDefault();
                            setModelPickerOpen(false);
                          }
                        }}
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

                            <div className="mt-0.5 space-y-0.5">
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
                                const rowButton = (
                                  <button
                                    key={
                                      managingVisibility
                                        ? undefined
                                        : `${group.profile_id}-${model.model_id}`
                                    }
                                    type="button"
                                    data-testid={`picker-model-${group.profile_id}-${model.model_id}`}
                                    onMouseEnter={() => {
                                      if (flatIdx >= 0) setModelCursor(flatIdx);
                                    }}
                                    onClick={() => pickModelOption(group, model)}
                                    className={cn(
                                      "flex items-center justify-between gap-2 rounded-md px-2 py-1.5 text-left font-mono text-micro transition",
                                      managingVisibility ? "min-w-0 flex-1" : "w-full",
                                      isModelHidden && "opacity-50",
                                      isCurrent
                                        ? "bg-accent/15 text-accent font-medium"
                                        : isFocused
                                          ? "bg-white/[0.08] text-slate-100"
                                          : "text-slate-300 hover:bg-black/[0.05] dark:hover:bg-white/[0.06]",
                                    )}
                                  >
                                    <span className="min-w-0 flex-1 truncate">
                                      {model.model_id}
                                    </span>
                                    <span className="flex shrink-0 items-center gap-1">
                                      {ctxBadge ? (
                                        <span className="rounded border border-line/70 bg-white/[0.02] px-1 py-0.5 text-[9px] text-slate-400">
                                          {ctxBadge}
                                        </span>
                                      ) : null}
                                      {model.is_reasoning ? (
                                        <span className="inline-flex items-center gap-0.5 rounded bg-accent/15 px-1 py-0.5 text-[9px] text-accent">
                                          <Brain className="h-2.5 w-2.5" />
                                          {t("ai.capReasoning")}
                                        </span>
                                      ) : null}
                                      {isCurrent ? (
                                        <Check className="h-3 w-3 text-accent" />
                                      ) : null}
                                    </span>
                                  </button>
                                );
                                if (!managingVisibility || !onToggleModelVisibility) {
                                  return rowButton;
                                }
                                return (
                                  <div
                                    key={`${group.profile_id}-${model.model_id}`}
                                    className="flex items-center gap-1"
                                  >
                                    {rowButton}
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

                  {canCycleThinking ? (
                    <div className="flex items-center justify-between gap-2 border-t border-line/70 bg-white/[0.015] px-2.5 py-1.5">
                      <span className="flex items-center gap-1 text-[11px] text-slate-400">
                        <Brain className="h-3 w-3 text-accent" />
                        {t("ai.thinkingLevel")}
                      </span>
                      <div className="inline-flex rounded-md border border-line bg-ink-950/60 p-0.5">
                        {resolvedSupportedThinking.map((lvl) => (
                          <button
                            key={lvl}
                            type="button"
                            data-testid={`popover-thinking-${lvl}`}
                            onClick={() => onSelectThinkingLevel?.(lvl)}
                            className={cn(
                              "rounded px-1.5 py-0.5 font-mono text-[10px] transition",
                              activeThinking === lvl
                                ? "bg-accent/20 text-accent font-medium"
                                : "text-slate-500 hover:text-slate-200",
                            )}
                          >
                            {t(thinkingLevelLabelKey(lvl))}
                          </button>
                        ))}
                      </div>
                    </div>
                  ) : null}

                  <div className="flex items-center justify-between gap-2 border-t border-line/70 bg-white/[0.01] p-1.5">
                    <button
                      type="button"
                      data-testid="composer-open-model-settings"
                      onClick={() => {
                        setModelPickerOpen(false);
                        onOpenModelSettings();
                      }}
                      className="flex items-center gap-1.5 rounded-lg px-2 py-1 text-left text-micro text-slate-300 transition hover:bg-black/[0.05] dark:hover:bg-white/[0.06] hover:text-slate-100"
                    >
                      <Settings2 className="h-3.5 w-3.5 shrink-0 text-slate-400" />
                      <span>{t("chat.modelManagePlans")}</span>
                    </button>
                    <span className="hidden pr-1 font-mono text-[9px] text-slate-500 sm:inline">
                      {t("chat.modelSearchHint")}
                    </span>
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
                  className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-accent text-ink-950 transition hover:bg-accent-soft active:scale-95"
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
                      className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full border border-line text-slate-400 transition hover:border-line-strong hover:text-slate-200"
                    >
                      <MessageSquarePlus className="h-3.5 w-3.5" />
                    </button>
                  ) : null}
                  <button
                    type="button"
                    onClick={onSend}
                    title={t("chat.queueAction")}
                    aria-label={t("chat.queueAction")}
                    className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-accent text-ink-950 transition hover:bg-accent-soft"
                  >
                    <ArrowUp className="h-3.5 w-3.5" />
                  </button>
                </div>
              )
            ) : (
              <button
                type="button"
                onClick={onSendPlain}
                disabled={(!input.trim() && !activeMode) || runPending}
                title={t("chat.send")}
                aria-label={t("chat.send")}
                className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-accent text-ink-950 transition hover:bg-accent-soft disabled:cursor-not-allowed disabled:opacity-40"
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
    </div>
  );
}
