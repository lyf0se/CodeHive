import { useEffect, useMemo, useRef, useState } from "react";
import {
  Activity,
  GitBranch,
  History,
  Plus,
  Settings2,
  X,
} from "lucide-react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate, useSearchParams } from "react-router-dom";
import { toast } from "sonner";

import { AgentAvatar } from "@/components/layout/AgentAvatar";

import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Input, Textarea } from "@/components/ui/Field";
import { Modal } from "@/components/ui/Modal";
import { PaneHeader, PaneHeaderButton } from "@/components/ui/PaneHeader";
import { api, type ConversationTreeNode } from "@/lib/api";
import { useI18n } from "@/i18n";
import type { Citation, Conversation, ThinkingLevel } from "@/lib/types";
import { cn } from "@/lib/utils";
import { useChatCommands } from "@/store/chatCommands";
import { useChatDraftStore } from "@/store/chatDraft";
import { interactionsFor, useChatInteractions } from "@/store/chatInteractions";
import { useSendBehavior } from "@/store/sendBehavior";
import { useSettingsStore } from "@/store/settings";
import { getVisibleMenuItems, type AddMenuAction } from "./AddMenu";
import { usePlanModeStore } from "@/store/planMode";
import { useApprovalMode } from "@/store/approvalMode";
import { buildChatSuggestions } from "./chatSuggestions";
import { AutoRetryHint } from "./AutoRetryHint";
import { CompactionHint } from "./CompactionHint";
import { ContextBreakdown } from "./ContextBreakdown";
import { ConversationTreePanel, isVisibleTreeNode } from "./ConversationTreePanel";
import { ExtensionSlots } from "./ExtensionSlots";
import { PlanStrip, latestTodos } from "./TurnContext";
import { WorktreeBar } from "./WorktreeBar";
import { useChatSession, type UiMessage } from "./useChatSession";
import { ComposerSeat, type ComposerMenu } from "./seats/ComposerSeat";
import { HistorySeat } from "./seats/HistorySeat";
import { MessageListSeat } from "./seats/MessageListSeat";
import { SessionTabsSeat } from "./seats/SessionTabsSeat";
import { ConversationTrajectoryView } from "./trajectory/ConversationTrajectoryView";

const NEW_DRAFT_KEY = "__new__";
const CHAT_READ_KEY = "codehive-chat-read";

/** 选中斜杠命令或技能胶囊后，清掉输入框开头残留的 `/xxx` 触发词。 */
export function stripLeadingSlash(value: string): string {
  return value.replace(/^\/[\w-]*\s?/, "");
}

function readReadMap(): Record<string, string> {
  if (typeof window === "undefined") return {};
  try {
    const raw = window.localStorage.getItem(CHAT_READ_KEY);
    if (!raw) return {};
    const parsed: unknown = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return {};
    return Object.fromEntries(
      Object.entries(parsed as Record<string, unknown>).filter(
        (entry): entry is [string, string] => typeof entry[1] === "string",
      ),
    );
  } catch {
    return {};
  }
}

export function AiPanel({
  workspaceId,
  workspaceName,
  hasIndex,
  width,
  open,
  onClose,
}: {
  workspaceId: string;
  workspaceName?: string;
  hasIndex: boolean;
  width: number;
  open: boolean;
  reviewMode?: boolean;
  onToggleReview?: () => void;
  onClose: () => void;
}) {
  const { t } = useI18n();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const openSettings = useSettingsStore((state) => state.openSettings);
  const sendBehavior = useSendBehavior((state) => state.behavior);
  const chatDraft = useChatDraftStore((state) => state.draft);
  const clearChatDraft = useChatDraftStore((state) => state.clearDraft);
  const newSessionTick = useChatCommands((state) => state.newSessionTick);
  const requestedConversationId = useChatCommands(
    (state) => state.requestedConversationId,
  );
  const consumeConversation = useChatCommands(
    (state) => state.consumeConversation,
  );
  const composerRef = useRef<HTMLTextAreaElement>(null);
  const draftIdRef = useRef<number | null>(null);
  const [searchParams] = useSearchParams();
  // 当前打开的文件决定嵌套 AGENT.md 的发现范围。
  const activePath = searchParams.get("path") ?? undefined;
  const scrollerRef = useRef<HTMLDivElement>(null);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [treeOpen, setTreeOpen] = useState(false);
  // 会话树分支切换请求是否在途：用于阻断发送、队列自动出队与切换类快捷键。
  const [treeSwitching, setTreeSwitching] = useState(false);
  const [contextOpen, setContextOpen] = useState(false);
  const [skillDetail, setSkillDetail] = useState<string | null>(null);
  const [renameTarget, setRenameTarget] = useState<{ id: string; title: string } | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<Conversation | null>(null);
  const [promptDialog, setPromptDialog] = useState<"goal" | "feedback" | null>(null);
  const planMode = usePlanModeStore((state) => state.enabled);

  type ComposerMode =
    | { type: "plan" }
    | { type: "goal" }
    | { type: "skill"; name: string };

  const [composerMode, setComposerMode] = useState<ComposerMode | null>(null);

  const handleClearMode = () => {
    setComposerMode(null);
  };

  // 目标 / 反馈的输入弹窗提交
  const submitPrompt = (value: string) => {
    const kind = promptDialog;
    setPromptDialog(null);
    if (!value.trim()) return;
    if (kind === "goal") {
      if (!conversationId) {
        toast.info(t("chat.compactNoConversation"));
        return;
      }
      void api
        .setConversationGoal(workspaceId, conversationId, value.trim())
        .then(() => toast.success(t("chat.goalSaved")))
        .catch((error: Error) => toast.error(error.message));
      return;
    }
    void api
      .sendFeedback(workspaceId, value.trim(), conversationId ?? undefined)
      .then(() => toast.success(t("chat.feedbackSent")))
      .catch((error: Error) => toast.error(error.message));
  };

  // 选中菜单项或斜杠命令项：激活对应胶囊模式（无需常驻多余按钮）
  const insertCommand = (action: AddMenuAction) => {
    if (action === "plan") {
      setInput((prev) => stripLeadingSlash(prev));
      setMenu(null);
      setComposerMode({ type: "plan" });
      requestAnimationFrame(() => composerRef.current?.focus());
      return;
    }
    if (action === "goal") {
      setInput((prev) => stripLeadingSlash(prev));
      setMenu(null);
      setComposerMode({ type: "goal" });
      requestAnimationFrame(() => composerRef.current?.focus());
      return;
    }
    if (action === "todos") {
      setInput((prev) => stripLeadingSlash(prev));
      setMenu(null);
      setPlanOpen((v) => !v);
      return;
    }
    if (action === "remember") {
      pickSkill("remember");
      return;
    }
    if (action === "memory") {
      setInput((prev) => stripLeadingSlash(prev));
      setMenu(null);
      void send("/memory");
      return;
    }
    if (action === "file") {
      // 保持 file 菜单开启并填充 @，不提前清空为 null
      onAddAction("file");
      return;
    }
    setMenu(null);
    setInput("");
    onAddAction(action);
  };

  // 发送时处理：胶囊模式优先分派，同时兼容内联指令
  const handleSend = () => {
    // 分支切换提交期间禁止发送：既避免切换竞争，也避免胶囊模式先产生副作用。
    if (treeSwitchingRef.current) return;
    const trimmed = input.trim();

    if (attachments.length > 0 && effectiveSupportsVision === false) {
      toast.error(t("chat.visionNotSupportedWarning"));
      return;
    }
    if (uploadingAttachments) return;

    // 1. 如果激活了 goal 目标胶囊：以 Coding Agent 主会话长程推进（不发废弃 /agent-runs）
    if (composerMode?.type === "goal") {
      if (!trimmed) return;
      setInput("");
      setComposerMode(null);
      if (conversationId) {
        void api
          .setConversationGoal(workspaceId, conversationId, trimmed)
          .catch(() => {});
      }
      void send(trimmed, { includeAttachments: true });
      return;
    }

    // 2. 如果激活了技能胶囊
    if (composerMode?.type === "skill") {
      const skillName = composerMode.name;
      if (!trimmed && skillName !== "reload" && skillName !== "memory" && skillName !== "pkg") return;
      setInput("");
      setComposerMode(null);
      void send(trimmed ? `/${skillName} ${trimmed}` : `/${skillName}`, {
        includeAttachments: true,
      });
      return;
    }

    // 3. 如果激活了 plan 计划胶囊
    if (composerMode?.type === "plan") {
      if (!trimmed) return;
      setInput("");
      setComposerMode(null);
      void send(`/plan ${trimmed}`, { includeAttachments: true });
      return;
    }

    if (!trimmed && attachments.length === 0) return;

    // 4. 用户键盘键入的 /goal
    const goalMatch = /^\/(?:goal|目标)(?:\s+([\s\S]*))?$/i.exec(trimmed);
    if (goalMatch) {
      const goalText = goalMatch[1]?.trim();
      if (goalText) {
        setInput("");
        if (conversationId) {
          void api
            .setConversationGoal(workspaceId, conversationId, goalText)
            .catch(() => {});
        }
        void send(goalText, { includeAttachments: true });
        return;
      }
      setComposerMode({ type: "goal" });
      setInput("");
      return;
    }

    // 5. 用户键盘键入的纯 /plan 或 /计划
    const planMatch = /^\/(?:plan|计划)(?:\s+([\s\S]*))?$/i.exec(trimmed);
    if (planMatch && !planMatch[1]?.trim()) {
      setComposerMode({ type: "plan" });
      setInput("");
      return;
    }

    // 6. 本地指令快捷切换
    if (/^\/todos$/i.test(trimmed)) {
      setPlanOpen((v) => !v);
      setInput("");
      return;
    }
    const feedbackMatch = /^\/feedback(?:\s+([\s\S]*))?$/i.exec(trimmed);
    if (feedbackMatch) {
      const fbText = feedbackMatch[1]?.trim();
      if (fbText) {
        setInput("");
        void api
          .sendFeedback(workspaceId, fbText, conversationId ?? undefined)
          .then(() => toast.success(t("chat.feedbackSent")))
          .catch((error: Error) => toast.error(error.message));
        return;
      }
      setPromptDialog("feedback");
      setInput("");
      return;
    }

    // 7. 普通发送（包含 /plan 正文 等，后端自动识别）
    void send();
  };

  // 命令的实际执行体。
  const onAddAction = (action: AddMenuAction) => {
    if (action === "image") {
      return;
    }
    if (action === "file") {
      setInput((prev) => {
        const cleaned = stripLeadingSlash(prev);
        return cleaned ? (cleaned.endsWith(" ") ? `${cleaned}@` : `${cleaned} @`) : "@";
      });
      setMenu({ kind: "file", query: "" });
      requestAnimationFrame(() => {
        const el = composerRef.current;
        if (el) {
          el.focus();
          const end = el.value.length;
          el.setSelectionRange(end, end);
        }
      });
      return;
    }
    if (action === "plan") {
      setPlanOpen((value) => !value);
      return;
    }
    if (action === "permission") {
      const modes: Array<"ask" | "auto" | "full"> = ["ask", "auto", "full"];
      const next = modes[(modes.indexOf(useApprovalMode.getState().mode) + 1) % modes.length];
      useApprovalMode.getState().setMode(next);
      toast.success(t(`chat.approval${next === "ask" ? "Ask" : next === "auto" ? "Auto" : "Full"}`));
      return;
    }
    if (action === "model") {
      openSettings("ai");
      return;
    }
    if (action === "compact") {
      if (!conversationId) {
        toast.info(t("chat.compactNoConversation"));
        return;
      }
      void api
        .compactConversation(workspaceId, conversationId)
        .then((result) => {
          if (result.compacted) {
            toast.success(t("chat.compacted", { count: result.compacted }));
            queryClient.invalidateQueries({ queryKey: ["messages", workspaceId] });
            queryClient.invalidateQueries({
              queryKey: ["context", workspaceId, conversationId],
            });
          } else {
            toast.info(t("chat.compactTooShort"));
          }
        })
        .catch((error: Error) => toast.error(error.message));
      return;
    }
    if (action === "export") {
      if (!conversationId) {
        toast.info(t("chat.compactNoConversation"));
        return;
      }
      void api
        .exportConversation(workspaceId, conversationId, "md")
        .then((text) => {
          const blob = new Blob([text], { type: "text/markdown;charset=utf-8" });
          const url = URL.createObjectURL(blob);
          const anchor = document.createElement("a");
          anchor.href = url;
          anchor.download = `conversation-${conversationId}.md`;
          anchor.click();
          URL.revokeObjectURL(url);
        })
        .catch((error: Error) => toast.error(error.message));
      return;
    }
    if (action === "context") {
      setContextOpen(true);
      return;
    }
    if (action === "goal" || action === "feedback") {
      setPromptDialog(action);
      return;
    }
    toast.info(t("chat.add.unsupported"));
  };
  const [renameTitle, setRenameTitle] = useState("");
  const [editTarget, setEditTarget] = useState<UiMessage | null>(null);
  const [editText, setEditText] = useState("");
  const [rewindTarget, setRewindTarget] = useState<{
    message: UiMessage;
    targetEntryId: string;
    fillComposer: boolean;
  } | null>(null);
  const [rewindSummary, setRewindSummary] = useState(false);
  const [rewindPending, setRewindPending] = useState(false);
  const {
    messages,
    input,
    setInput,
    attachments,
    uploadingAttachments,
    addImageFiles,
    removeAttachment,
    pending,
    compaction,
    autoRetry,
    uiSlots,
    hasEarlier,
    loadingEarlier,
    loadEarlier,
    queued,
    queuePaused,
    removeQueued,
    editQueued,
    promoteQueued,
    conversationId,
    conversations,
    conversationQuery,
    setConversationQuery,
    conversationLimit,
    loadMoreConversations,
    startNewSession,
    openConversation,
    send,
    interject,
    regenerate,
    editMessage,
    stop,
    interaction,
    resolveInteraction,
    approvePlan,
  } = useChatSession(workspaceId, activePath, { blockSend: treeSwitching });

  // 当前会话身份：会话树切换的迟到回调据此判断是否仍然属于同一会话。
  const sessionKey = `${workspaceId}:${conversationId ?? ""}`;
  const sessionKeyRef = useRef(sessionKey);
  sessionKeyRef.current = sessionKey;
  // 切换在途镜像：事件监听器与快捷键派发读取最新值，无需重注册。
  const treeSwitchingRef = useRef(treeSwitching);
  treeSwitchingRef.current = treeSwitching;

  // Esc Esc 停止生成（与参考实现一致：两次 Esc 间隔小于 800ms）。
  useEffect(() => {
    let last = 0;
    const handler = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || !pending) return;
      const now = Date.now();
      if (now - last < 800) {
        event.preventDefault();
        last = 0;
        stop();
        return;
      }
      last = now;
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, [pending, stop]);

  const [answer, setAnswer] = useState("");
  const [planOpen, setPlanOpen] = useState(false);
  const [trajectoryOpen, setTrajectoryOpen] = useState(false);
  const plan = useMemo(() => latestTodos(messages), [messages]);
  const [openTabs, setOpenTabs] = useState<{ id: string; title: string }[]>([]);
  const draftsRef = useRef<Record<string, string>>({});
  const scrollPositionsRef = useRef<Record<string, number>>({});
  const restoreScrollRef = useRef<string | null>(null);
  const readMapRef = useRef<Record<string, string>>(readReadMap());
  const conversationById = useMemo(
    () => new Map((conversations.data ?? []).map((item) => [item.id, item])),
    [conversations.data],
  );
  const interactionRecords = useChatInteractions((state) => state.records);
  const storedInteractions = useMemo(
    () =>
      workspaceId && conversationId
        ? interactionsFor(interactionRecords, workspaceId, conversationId)
        : [],
    [interactionRecords, workspaceId, conversationId],
  );
  const draftKey = conversationId ?? NEW_DRAFT_KEY;

  useEffect(() => {
    setAnswer("");
  }, [interaction?.data.id]);

  useEffect(() => {
    if (!interaction) return;
    requestAnimationFrame(() => {
      const scroller = scrollerRef.current;
      if (scroller) scroller.scrollTop = scroller.scrollHeight;
    });
  }, [interaction]);

  useEffect(() => {
    setOpenTabs([]);
    draftsRef.current = {};
    scrollPositionsRef.current = {};
    // 切工作区后旧会话已失效，会话树与轨迹视图一并收起。
    setTreeOpen(false);
    setTrajectoryOpen(false);
    setRewindTarget(null);
  }, [workspaceId]);

  const prevDraftKeyRef = useRef(draftKey);
  useEffect(() => {
    if (prevDraftKeyRef.current !== draftKey) {
      prevDraftKeyRef.current = draftKey;
      return;
    }
    draftsRef.current[draftKey] = input;
  }, [draftKey, input]);

  useEffect(() => {
    if (!conversationId) return;
    setOpenTabs((prev) => {
      const existing = prev.find((tab) => tab.id === conversationId);
      const title =
        conversationById.get(conversationId)?.title ??
        existing?.title ??
        t("chat.session");
      return existing
        ? prev.map((tab) =>
            tab.id === conversationId ? { ...tab, title } : tab,
          )
        : [...prev, { id: conversationId, title }];
    });
  }, [conversationId, conversationById, t]);

  useEffect(() => {
    if (!conversationId) return;
    const item = conversationById.get(conversationId);
    if (!item) return;
    readMapRef.current[item.id] = item.updated_at;
    try {
      window.localStorage.setItem(CHAT_READ_KEY, JSON.stringify(readMapRef.current));
    } catch {
      /* private mode */
    }
  }, [conversationId, conversationById]);

  // Diff 选区 → AI：只预填输入框，由用户确认后发送。
  useEffect(() => {
    if (!chatDraft || chatDraft.id === draftIdRef.current) return;
    draftIdRef.current = chatDraft.id;
    const reference =
      chatDraft.startLine === chatDraft.endLine
        ? `${chatDraft.path}:${chatDraft.startLine}`
        : `${chatDraft.path}:${chatDraft.startLine}-${chatDraft.endLine}`;
    const fence = chatDraft.code.includes("```") ? "````" : "```";
    const code = `${fence}${chatDraft.language ?? ""}\n${chatDraft.code}\n${fence}`;
    const prompt = chatDraft.prompt
      ? chatDraft.prompt
      : chatDraft.note
        ? t("chat.commentAskPrompt", { note: chatDraft.note, ref: reference, code })
        : t("chat.diffAskPrompt", { ref: reference, code });
    setInput(prompt);
    clearChatDraft();
    requestAnimationFrame(() => {
      const element = composerRef.current;
      if (!element) return;
      element.focus();
      const end = element.value.length;
      element.setSelectionRange(end, end);
    });
  }, [chatDraft, clearChatDraft, setInput, t]);

  const aiConfig = useQuery({
    queryKey: ["ai-config"],
    queryFn: api.aiConfig,
    enabled: open,
    staleTime: 60_000,
  });
  const aiRegistry = useQuery({
    queryKey: ["ai-registry"],
    queryFn: async () => {
      if (typeof api.aiRegistry !== "function") return null;
      try {
        return (await api.aiRegistry()) ?? null;
      } catch {
        return null;
      }
    },
    enabled: open,
    staleTime: 60_000,
    retry: false,
  });
  const switchChatModel = useMutation({
    mutationFn: ({
      profileId,
      provider,
      modelId,
      thinkingLevel,
      activate,
    }: {
      profileId: string;
      provider: string;
      modelId: string;
      thinkingLevel?: ThinkingLevel;
      activate?: boolean;
      silent?: boolean;
    }) =>
      api.switchModel({
        profile_id: profileId,
        provider,
        model: modelId,
        ...(thinkingLevel ? { thinking_level: thinkingLevel } : {}),
        ...(activate === false ? { activate: false } : {}),
      }),
    onSuccess: (data, variables) => {
      queryClient.setQueryData(["ai-config"], data);
      queryClient.invalidateQueries({ queryKey: ["ai-registry"] });
      queryClient.invalidateQueries({ queryKey: ["health"] });
      if (!variables.silent) {
        toast.success(t("chat.modelSwitched", { model: data.llm.model }));
      }
    },
    onError: (error: Error) => toast.error(error.message),
  });
  const refreshRegistry = useMutation({
    mutationFn: (_opts?: { silent?: boolean }) => api.refreshAiRegistry({ force: true }),
    onSuccess: (data, variables) => {
      queryClient.setQueryData(["ai-registry"], data);
      queryClient.invalidateQueries({ queryKey: ["ai-config"] });
      if (!variables?.silent) {
        toast.success(t("chat.modelRefreshed"));
      }
    },
    onError: (error: Error, variables) => {
      if (!variables?.silent) {
        toast.error(error.message);
      }
    },
  });
  const switchConversationModel = useMutation({
    mutationFn: ({
      targetConversationId,
      profileId,
      provider,
      modelId,
      thinkingLevel,
    }: {
      targetConversationId: string;
      profileId?: string;
      provider?: string;
      modelId: string;
      thinkingLevel?: ThinkingLevel;
      silent?: boolean;
    }) =>
      api.updateConversationModel(workspaceId, targetConversationId, {
        ...(profileId ? { profile_id: profileId } : {}),
        ...(provider ? { provider } : {}),
        model: modelId,
        ...(thinkingLevel ? { thinking_level: thinkingLevel } : {}),
      }),
    onSuccess: (updated, variables) => {
      queryClient.setQueriesData<Conversation[]>(
        { queryKey: ["conversations", workspaceId] },
        (prev) => {
          if (!prev) return prev;
          return prev.map((item) =>
            item.id === updated.id ? { ...item, ...updated } : item,
          );
        },
      );
      queryClient.invalidateQueries({ queryKey: ["conversations", workspaceId] });
      queryClient.invalidateQueries({
        queryKey: ["context", workspaceId, variables.targetConversationId],
      });
      if (!variables.silent) {
        toast.success(
          t("chat.modelSwitched", { model: updated.model_id ?? variables.modelId }),
        );
      }
    },
    onError: (error: Error) => toast.error(error.message),
  });

  const activeConversation = conversationId
    ? conversationById.get(conversationId)
    : undefined;
  const hasBoundModel = Boolean(
    activeConversation &&
      (activeConversation.model_id ||
        activeConversation.model_profile_id ||
        activeConversation.model_provider),
  );
  const effectiveModelLabel = hasBoundModel
    ? activeConversation?.model_id || undefined
    : aiConfig.data?.llm?.model;
  const effectiveProfileId = hasBoundModel
    ? activeConversation?.model_profile_id || undefined
    : aiConfig.data?.llm?.profile_id;
  const effectiveProvider = hasBoundModel
    ? activeConversation?.model_provider || undefined
    : aiConfig.data?.llm?.provider;
  const effectiveThinkingLevel = hasBoundModel
    ? activeConversation?.thinking_level || undefined
    : aiConfig.data?.llm?.thinking_level;
  const effectiveSupportedThinkingLevels = useMemo(() => {
    const groups = aiRegistry.data?.groups;
    if (groups && effectiveModelLabel) {
      for (const group of groups) {
        if (effectiveProfileId && group.profile_id !== effectiveProfileId) continue;
        const found = group.models.find((m) => m.model_id === effectiveModelLabel);
        if (found?.supported_thinking_levels?.length) {
          return found.supported_thinking_levels;
        }
      }
    }
    return aiConfig.data?.llm?.supported_thinking_levels;
  }, [
    aiRegistry.data?.groups,
    effectiveModelLabel,
    effectiveProfileId,
    aiConfig.data?.llm?.supported_thinking_levels,
  ]);
  const effectiveSupportsVision = useMemo(() => {
    const groups = aiRegistry.data?.groups;
    if (groups && effectiveModelLabel) {
      for (const group of groups) {
        if (effectiveProfileId && group.profile_id !== effectiveProfileId) continue;
        const found = group.models.find((m) => m.model_id === effectiveModelLabel);
        if (found && typeof found.supports_vision === "boolean") {
          return found.supports_vision;
        }
      }
    }
    return aiConfig.data?.llm?.supports_vision;
  }, [
    aiRegistry.data?.groups,
    effectiveModelLabel,
    effectiveProfileId,
    aiConfig.data?.llm?.supports_vision,
  ]);

  const context = useQuery({
    queryKey: ["context", workspaceId, conversationId],
    queryFn: () => api.contextStats(workspaceId, conversationId!),
    enabled: Boolean(workspaceId && conversationId),
  });
  // 与 Topbar / SCM 共用同一份 git 状态，不额外发请求。
  const git = useQuery({
    queryKey: ["git", workspaceId],
    queryFn: () => api.gitStatus(workspaceId),
    enabled: open,
    staleTime: 15_000,
  });
  const liveTests = useQuery({
    queryKey: ["side-tests", workspaceId],
    queryFn: () => api.listTests(workspaceId),
    enabled: open,
  });
  // 查询当前会话的 Worktree 隔离状态；兼容未 mock 该方法的历史单测。
  const worktreeQuery = useQuery({
    queryKey: ["conversation-worktree", workspaceId, conversationId],
    enabled: Boolean(
      open &&
        workspaceId &&
        conversationId &&
        typeof api.getConversationWorktree === "function",
    ),
    queryFn: async () => {
      if (!conversationId || typeof api.getConversationWorktree !== "function") {
        return null;
      }
      try {
        return await api.getConversationWorktree(workspaceId, conversationId, true);
      } catch {
        return null;
      }
    },
  });
  // 会话单轮生成结束后自动刷新 Worktree 改动文件数与 Diff。
  const prevPendingRef = useRef(pending);
  useEffect(() => {
    const wasPending = prevPendingRef.current;
    prevPendingRef.current = pending;
    if (
      wasPending &&
      !pending &&
      conversationId &&
      worktreeQuery.data?.active &&
      typeof api.getConversationWorktree === "function"
    ) {
      void queryClient.invalidateQueries({
        queryKey: ["conversation-worktree", workspaceId, conversationId],
      });
    }
  }, [pending, conversationId, workspaceId, worktreeQuery.data?.active, queryClient]);

  const handleWorktreeStatusChanged = () => {
    if (conversationId) {
      void queryClient.invalidateQueries({
        queryKey: ["conversation-worktree", workspaceId, conversationId],
      });
    }
    void queryClient.invalidateQueries({ queryKey: ["git", workspaceId] });
  };
  // 稳定数组身份，避免下方 useMemo 每次渲染都重算（react-hooks/exhaustive-deps）。
  const workspaceChanges = useMemo(
    () => (git.data?.available ? git.data.changes : []),
    [git.data],
  );
  const runtimeTests = useMemo(
    () => (Array.isArray(liveTests.data) ? liveTests.data : []),
    [liveTests.data],
  );
  const suggestions = useMemo(
    () =>
      buildChatSuggestions({
        changes: workspaceChanges,
        branch: git.data?.available ? git.data.branch : undefined,
        tests: runtimeTests,
        recent: conversations.data?.[0],
        workspaceName,
        t,
      }),
    [workspaceChanges, git.data, runtimeTests, conversations.data, workspaceName, t],
  );
  const skillInfo = useQuery({
    queryKey: ["skill", workspaceId, skillDetail],
    queryFn: () => api.skill(workspaceId, skillDetail!),
    enabled: Boolean(workspaceId && skillDetail),
  });
  const archiveSession = useMutation({
    mutationFn: (id: string) => api.archiveConversation(workspaceId, id),
    onSuccess: (_data, id) => {
      toast.success(t("chat.archived"));
      setOpenTabs((tabs) => tabs.filter((tab) => tab.id !== id));
      if (id === conversationId) {
        // 归档当前会话后已无树可导航，同步收起会话树入口。
        setTreeOpen(false);
        startNewSession();
      }
      queryClient.invalidateQueries({ queryKey: ["conversations", workspaceId] });
    },
    onError: (error: Error) =>
      toast.error(t("chat.archiveFailed"), { description: error.message }),
  });

  const deleteSession = useMutation({
    mutationFn: (id: string) => api.deleteConversation(workspaceId, id, true),
    onSuccess: (_data, id) => {
      toast.success(t("chat.deleted"));
      setDeleteTarget(null);
      setOpenTabs((tabs) => tabs.filter((tab) => tab.id !== id));
      if (id === conversationId) {
        setTreeOpen(false);
        startNewSession();
      }
      queryClient.invalidateQueries({ queryKey: ["conversations", workspaceId] });
    },
    onError: (error: Error) =>
      toast.error(t("chat.deleteFailed"), { description: error.message }),
  });

  const forkSession = useMutation({
    mutationFn: (id: string) => api.forkConversation(workspaceId, id),
    onSuccess: (forked) => {
      toast.success(t("chat.forked"));
      queryClient.invalidateQueries({ queryKey: ["conversations", workspaceId] });
      void openConversation(forked.id);
    },
    onError: (error: Error) => toast.error(error.message),
  });


  const renameSession = useMutation({
    mutationFn: () =>
      api.renameConversation(workspaceId, renameTarget!.id, renameTitle.trim()),
    onSuccess: () => {
      toast.success(t("chat.renamed"));
      setRenameTarget(null);
      queryClient.invalidateQueries({ queryKey: ["conversations", workspaceId] });
    },
    onError: (error: Error) =>
      toast.error(t("chat.renameFailed"), { description: error.message }),
  });

  const usedTokens = context.data?.used ?? 0;
  const contextLimit = context.data?.limit ?? 1_000_000;
  const usedPct = contextLimit ? Math.min(100, (usedTokens / contextLimit) * 100) : 0;

  const [menu, setMenu] = useState<ComposerMenu | null>(null);
  const [menuIndex, setMenuIndex] = useState(0);
  const menuListRef = useRef<HTMLDivElement>(null);
  const skills = useQuery({
    queryKey: ["skills", workspaceId],
    queryFn: () => api.skills(workspaceId!),
    enabled: Boolean(workspaceId) && (menu?.kind === "skill" || menu?.kind === "command"),
    staleTime: 60_000,
  });
  const mentionFiles = useQuery({
    queryKey: ["mention-files", workspaceId, menu?.query],
    queryFn: () => api.files(workspaceId!, menu?.query ?? "", 8),
    enabled: Boolean(workspaceId) && menu?.kind === "file",
  });

  // 仅当用户原本处于底部附近时跟随流式输出滚动，且通过 rAF 合帧避免每帧强制同步回流。
  const scrollRafRef = useRef<number | null>(null);
  const isNearBottomRef = useRef(true);

  useEffect(() => {
    const scroller = scrollerRef.current;
    if (!scroller) return;
    if (restoreScrollRef.current) {
      const key = restoreScrollRef.current;
      restoreScrollRef.current = null;
      scroller.scrollTop = scrollPositionsRef.current[key] ?? scroller.scrollHeight;
      isNearBottomRef.current =
        scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 280;
      return;
    }
    if (!isNearBottomRef.current) return;
    if (scrollRafRef.current !== null) return;
    scrollRafRef.current = window.requestAnimationFrame(() => {
      scrollRafRef.current = null;
      const node = scrollerRef.current;
      if (node && isNearBottomRef.current) {
        node.scrollTop = node.scrollHeight;
      }
    });
  }, [messages]);

  useEffect(() => {
    if (!pending || typeof ResizeObserver === "undefined") return;
    const scroller = scrollerRef.current;
    const target = scroller?.firstElementChild ?? scroller;
    if (!scroller || !target) return;
    const observer = new ResizeObserver(() => {
      if (!isNearBottomRef.current || scrollRafRef.current !== null) return;
      scrollRafRef.current = window.requestAnimationFrame(() => {
        scrollRafRef.current = null;
        const node = scrollerRef.current;
        if (node && isNearBottomRef.current) {
          node.scrollTop = node.scrollHeight;
        }
      });
    });
    observer.observe(target);
    return () => {
      observer.disconnect();
      if (scrollRafRef.current !== null) {
        window.cancelAnimationFrame(scrollRafRef.current);
        scrollRafRef.current = null;
      }
    };
  }, [pending]);

  const openCitation = (citation: Citation) => {
    navigate(
      `/w/${workspaceId}/code?path=${encodeURIComponent(citation.path)}&line=${citation.start_line}`,
    );
  };

  const handleScroll = () => {
    const key = conversationId ?? NEW_DRAFT_KEY;
    const scroller = scrollerRef.current;
    if (!scroller) return;
    scrollPositionsRef.current[key] = scroller.scrollTop;
    isNearBottomRef.current =
      scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 280;
  };

  const tabSwitchEpochRef = useRef(0);

  const switchTab = async (id: string) => {
    if (id === conversationId || pending) return;
    const switchEpoch = ++tabSwitchEpochRef.current;
    const currentKey = conversationId ?? NEW_DRAFT_KEY;
    draftsRef.current[currentKey] = input;
    const nextDraft = draftsRef.current[id] ?? "";
    scrollPositionsRef.current[currentKey] =
      scrollerRef.current?.scrollTop ?? 0;
    restoreScrollRef.current = id;
    const opened = await openConversation(id);
    if (!opened || switchEpoch !== tabSwitchEpochRef.current) return;
    draftsRef.current[id] = nextDraft;
    setInput(nextDraft);
  };

  const closeTab = (id: string) => {
    if (pending && id === conversationId) return;
    const remaining = openTabs.filter((tab) => tab.id !== id);
    setOpenTabs(remaining);
    if (id === conversationId) {
      if (remaining.length) {
        void switchTab(remaining[remaining.length - 1].id);
      } else {
        // 关闭最后一个标签后回到空态，会话树入口一并收起。
        setTreeOpen(false);
        startNewSession();
      }
    }
  };

  // 监听器用 ref 拿最新的 closeTab 与 handleNewSession，避免 useCallback 依赖链一路蔓延。
  const closeTabRef = useRef(closeTab);
  closeTabRef.current = closeTab;

  const handleNewSession = () => {
    const currentKey = conversationId ?? NEW_DRAFT_KEY;
    draftsRef.current[currentKey] = input;
    scrollPositionsRef.current[currentKey] =
      scrollerRef.current?.scrollTop ?? 0;
    // 新会话没有可导航的树，收起入口，避免后续会话自动弹出旧面板。
    setTreeOpen(false);
    startNewSession();
  };
  const handleNewSessionRef = useRef(handleNewSession);
  handleNewSessionRef.current = handleNewSession;

  // 全局快捷键派发的会话动作（注册表在 lib/shortcuts.ts）。
  useEffect(() => {
    const handler = (event: Event) => {
      const command = (event as CustomEvent<string>).detail;
      // 分支切换在途时，所有会改变当前会话的快捷键一律不响应，避免切换结果错位。
      if (
        treeSwitchingRef.current &&
        (command === "newConversation" ||
          command === "archiveConversation" ||
          command === "forkConversation" ||
          command === "closeTab")
      ) {
        return;
      }
      if (command === "newConversation") {
        handleNewSessionRef.current();
        return;
      }
      if (!conversationId) return;
      if (command === "archiveConversation") {
        archiveSession.mutate(conversationId);
      } else if (command === "forkConversation") {
        forkSession.mutate(conversationId);
      } else if (command === "closeTab" && conversationId) {
        closeTabRef.current(conversationId);
      } else if (command === "renameConversation") {
        const list = conversations.data ?? [];
        const active = list.find((item) => item.id === conversationId);
        setRenameTitle(active?.title ?? "");
        setRenameTarget({ id: conversationId, title: active?.title ?? "" });
      }
    };
    window.addEventListener("codehive:command", handler);
    return () => window.removeEventListener("codehive:command", handler);
  }, [conversationId, conversations.data, archiveSession, forkSession, setRenameTarget, openConversation]);

  const lastNewSessionTick = useRef(newSessionTick);

  useEffect(() => {
    if (newSessionTick === lastNewSessionTick.current) return;
    lastNewSessionTick.current = newSessionTick;
    handleNewSession();
    // 刻意只依赖 tick：handleNewSession 每次渲染都是新身份，
    // 加进依赖会在无关渲染时重复开新会话。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [newSessionTick]);

  useEffect(() => {
    if (!requestedConversationId) return;
    void switchTab(requestedConversationId);
    consumeConversation();
    // switchTab 闭包读取的 tab 状态由 requestedConversationId 驱动，
    // 按需触发即可；加依赖会导致同一请求重复切换。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [requestedConversationId, consumeConversation]);

  const updateMenu = (value: string, caret: number) => {
    const before = value.slice(0, caret);
    // `/` 打开命令菜单（与参考实现一致：+ 与 / 是同一个候选列表）。
    const slash = /^\/([\w-]*)$/.exec(before);
    if (slash) {
      setMenu({ kind: "command", query: slash[1], scope: "slash" });
      return;
    }
    const file = /(?:^|\s)@([\w./-]*)$/.exec(before);
    if (file) {
      setMenu({ kind: "file", query: file[1] });
      return;
    }
    setMenu(null);
  };

  // ComposerSeat 的输入 onChange 统一入口：写回草稿 + 探测菜单（顺序不变）。
  const handleComposerChange = (value: string, caret: number) => {
    setInput(value);
    updateMenu(value, caret);
  };

  const pickSkill = (name: string) => {
    setInput((prev) => stripLeadingSlash(prev));
    setMenu(null);
    setComposerMode({ type: "skill", name });
    requestAnimationFrame(() => composerRef.current?.focus());
  };

  const pickFile = (path: string) => {
    const caret = composerRef.current?.selectionStart ?? input.length;
    setInput((value) => {
      const pos = Math.min(caret, value.length);
      const before = value.slice(0, pos);
      const after = value.slice(pos);
      const replacedBefore = before.replace(/@([\w./-]*)$/, `@${path} `);
      if (replacedBefore !== before) return `${replacedBefore}${after}`;
      return value.replace(/@([\w./-]*)$/, `@${path} `);
    });
    setMenu(null);
  };

  useEffect(() => setMenuIndex(0), [menu?.kind, menu?.query]);

  // 键盘选择时让当前项始终留在可视区域内（列表可滚动）。
  useEffect(() => {
    const list = menuListRef.current;
    if (!list) return;
    const item = list.querySelector<HTMLElement>(`[data-menu-index="${menuIndex}"]`);
    item?.scrollIntoView({ block: "nearest" });
  }, [menuIndex, menu]);

  // 点击菜单之外的任何位置都收起技能 / 文件菜单。
  useEffect(() => {
    if (!menu) return;
    const close = (event: MouseEvent) => {
      const target = event.target as HTMLElement | null;
      if (!target) return;
      if (menuListRef.current?.contains(target)) return;
      if (target.closest("[data-command-menu]")) return;
      if (target.closest("[data-command-trigger]")) return;
      if (target.closest("[data-skill-trigger]")) return;
      setMenu(null);
    };
    window.addEventListener("mousedown", close);
    return () => window.removeEventListener("mousedown", close);
  }, [menu]);

  const skillChoices = [
    { name: "remember", description: t("chat.commandRemember") },
    { name: "memory", description: t("chat.commandMemory") },
    { name: "reload", description: t("chat.commandReload") },
    { name: "pkg", description: t("chat.commandPkg") },
    ...(skills.data ?? []),
  ].filter((skill) => skill.name.toLowerCase().includes(menu?.query.toLowerCase() ?? ""));

  const commandItems = useMemo(() => {
    if (menu?.kind !== "command") return [];
    return getVisibleMenuItems(
      menu.scope ?? "slash",
      menu.query,
      skills.data ?? [],
      t,
    );
  }, [menu?.kind, menu?.scope, menu?.query, skills.data, t]);

  const menuTotal =
    menu?.kind === "command"
      ? commandItems.length
      : menu?.kind === "skill"
        ? skillChoices.length
        : menu?.kind === "file"
          ? (mentionFiles.data ?? []).length
          : 0;

  const menuOptions =
    menu?.kind === "command"
      ? commandItems
      : menu?.kind === "skill"
        ? skillChoices.slice(0, 30)
        : menu?.kind === "file"
          ? (mentionFiles.data ?? []).slice(0, 8)
          : [];

  return (
    <aside
      className={cn(
        "ai-panel relative min-h-0 shrink-0 flex-col overflow-hidden bg-[var(--surface-raised)]",
        open ? "flex" : "hidden",
      )}
      style={{ width: `min(var(--ai-w, ${width}px), var(--ai-max-w, 100%))` }}
      aria-label={t("panel.assistant")}
    >
      <PaneHeader
        icon={<AgentAvatar size={20} />}
        title={workspaceName ?? t("panel.assistant")}
        titleClassName="text-slate-100 font-semibold"
        actions={
          <>
            <PaneHeaderButton
              label={t("chat.trajectoryTitle")}
              onClick={() => setTrajectoryOpen((value) => !value)}
              pressed={trajectoryOpen}
            >
              <Activity className="h-3.5 w-3.5" />
            </PaneHeaderButton>
            <PaneHeaderButton
              label={t("chat.tree.title")}
              onClick={() => {
                if (!conversationId) {
                  toast.info(t("chat.tree.noConversation"));
                  return;
                }
                setTreeOpen((value) => !value);
              }}
              pressed={treeOpen}
            >
              <GitBranch className="h-3.5 w-3.5" />
            </PaneHeaderButton>
            <PaneHeaderButton
              label={t("chat.history")}
              onClick={() => setHistoryOpen((value) => !value)}
              pressed={historyOpen}
            >
              <History className="h-3.5 w-3.5" />
            </PaneHeaderButton>
            <PaneHeaderButton
              label={t("chat.settings")}
              onClick={() => openSettings("ai")}
            >
              <Settings2 className="h-3.5 w-3.5" />
            </PaneHeaderButton>
            <PaneHeaderButton label={t("chat.newSession")} onClick={handleNewSession}>
              <Plus className="h-3.5 w-3.5" />
            </PaneHeaderButton>
            <PaneHeaderButton label={t("common.close")} onClick={onClose}>
              <X className="h-3.5 w-3.5" />
            </PaneHeaderButton>
          </>
        }
      />

      {treeOpen && conversationId ? (
        <ConversationTreePanel
          // 会话变化时重置面板内部状态（确认框、摘要开关与错误提示）。
          key={`${workspaceId}:${conversationId}`}
          workspaceId={workspaceId}
          conversationId={conversationId}
          open={open}
          disabled={pending}
          isSessionCurrent={() =>
            sessionKeyRef.current === `${workspaceId}:${conversationId}`
          }
          onSwitchPendingChange={setTreeSwitching}
          onClose={() => setTreeOpen(false)}
          onSwitched={(id) => {
            // 双保险：父组件再次确认仍停留在发起切换的会话。
            if (sessionKeyRef.current !== `${workspaceId}:${conversationId}`) return;
            void openConversation(id);
          }}
        />
      ) : null}

      {historyOpen ? (
        <HistorySeat
          query={conversationQuery}
          onQueryChange={setConversationQuery}
          conversations={conversations.data ?? []}
          conversationId={conversationId}
          onSwitchTab={(id) => {
            void switchTab(id);
            setHistoryOpen(false);
          }}
          onRename={(item) => {
            setRenameTarget({ id: item.id, title: item.title });
            setRenameTitle(item.title);
          }}
          onArchive={(id) => archiveSession.mutate(id)}
          onDelete={(item) => setDeleteTarget(item)}
          archivePending={archiveSession.isPending}
          deletePending={deleteSession.isPending}
          canLoadMore={(conversations.data?.length ?? 0) >= conversationLimit}
          onLoadMore={loadMoreConversations}
        />
      ) : null}

      {openTabs.length ? (
        <SessionTabsSeat
          tabs={openTabs}
          conversationById={conversationById}
          readMap={readMapRef.current}
          conversationId={conversationId}
          pending={pending}
          onSwitchTab={(id) => void switchTab(id)}
          onCloseTab={closeTab}
          onNewSession={handleNewSession}
        />
      ) : null}

      {trajectoryOpen ? (
        <div className="min-h-0 flex-1 overflow-hidden">
          <ConversationTrajectoryView
            workspaceId={workspaceId}
            conversationId={conversationId}
            messages={messages}
            pending={pending}
            onSwitchToChat={() => setTrajectoryOpen(false)}
          />
        </div>
      ) : (
        <>
          {conversationId && typeof api.enableConversationWorktree === "function" ? (
            <WorktreeBar
              workspaceId={workspaceId}
              conversationId={conversationId}
              status={worktreeQuery.data}
              disabled={pending}
              onStatusChanged={handleWorktreeStatusChanged}
            />
          ) : null}

          <PlanStrip
            todos={plan.todos}
            open={planOpen}
            onToggle={() => setPlanOpen((value) => !value)}
          />
          <ExtensionSlots area="status" slots={uiSlots?.status} />
          <CompactionHint compaction={compaction} />
          <AutoRetryHint autoRetry={autoRetry} />
          <MessageListSeat
            scrollerRef={scrollerRef}
            onScroll={handleScroll}
            messages={messages}
            storedInteractions={storedInteractions}
            interaction={interaction}
            answer={answer}
            setAnswer={setAnswer}
            onResolve={resolveInteraction}
            pending={pending}
            hideTodosIndex={plan.index}
            hasEarlier={hasEarlier}
            loadingEarlier={loadingEarlier}
            onLoadEarlier={() => void loadEarlier()}
            onCitation={openCitation}
            workspaceId={workspaceId}
            conversationId={conversationId ?? undefined}
            canApprovePlan={planMode && !pending}
            onProceedPlan={(planText) => void approvePlan(planText)}
            onRestoreCheckpoint={() => {
              void queryClient.invalidateQueries({ queryKey: ["git", workspaceId] });
              void queryClient.invalidateQueries({ queryKey: ["git-diff", workspaceId] });
              void queryClient.invalidateQueries({ queryKey: ["file", workspaceId] });
              void queryClient.invalidateQueries({ queryKey: ["tree", workspaceId] });
              void queryClient.invalidateQueries({ queryKey: ["symbols", workspaceId] });
              if (conversationId) {
                void queryClient.invalidateQueries({
                  queryKey: ["conversation-worktree", workspaceId, conversationId],
                });
              }
            }}
            onEdit={(message) => {
              setEditTarget(message);
              setEditText(message.content);
            }}
            onRewind={(message) => {
              if (
                pending ||
                treeSwitchingRef.current ||
                !conversationId ||
                typeof api.getConversationTree !== "function"
              ) {
                return;
              }
              const currentConvId = conversationId;
              const currentSessionKey = `${workspaceId}:${currentConvId}`;
              void api
                .getConversationTree(workspaceId, currentConvId)
                .then((tree) => {
                  if (sessionKeyRef.current !== currentSessionKey) return;
                  const nodes = tree.nodes ?? [];
                  const byId = new Map<string, ConversationTreeNode>(
                    nodes.map((n) => [n.id, n]),
                  );
                  const previewHead = message.content.trim().slice(0, 60);
                  const matched =
                    nodes.find((n) => n.message_id === message.id) ??
                    nodes.find(
                      (n) =>
                        n.kind === "message" &&
                        n.role === "user" &&
                        Boolean(previewHead) &&
                        n.preview.includes(previewHead),
                    );
                  if (!matched) {
                    toast.info(t("chat.rewindNoNode"));
                    return;
                  }
                  let cursor: string | null = matched.parent_id;
                  const visited = new Set<string>([matched.id]);
                  let visibleParent: ConversationTreeNode | null = null;
                  while (cursor && !visited.has(cursor)) {
                    visited.add(cursor);
                    const node = byId.get(cursor);
                    if (!node) break;
                    if (isVisibleTreeNode(node)) {
                      visibleParent = node;
                      break;
                    }
                    cursor = node.parent_id;
                  }
                  setRewindSummary(false);
                  setRewindTarget({
                    message,
                    targetEntryId: visibleParent ? visibleParent.id : matched.id,
                    fillComposer: Boolean(visibleParent),
                  });
                })
                .catch(() => {
                  toast.info(t("chat.rewindNoNode"));
                });
            }}
            onRegenerate={() => void regenerate()}
            onOpenFile={(path) => {
              const isPreviewImage = /\.(svg|png|jpe?g|gif|webp|ico|bmp|avif)$/i.test(path);
              const useDiff = Boolean(git.data?.available) && !isPreviewImage;
              navigate(
                useDiff
                  ? `/w/${workspaceId}/code?path=${encodeURIComponent(path)}&diff=1`
                  : `/w/${workspaceId}/code?path=${encodeURIComponent(path)}`,
              );
            }}
            onPreviewFile={(path) =>
              navigate(`/w/${workspaceId}/code?path=${encodeURIComponent(path)}&view=preview`)
            }
            onOpenRun={(runId) => navigate(`/w/${workspaceId}/runs/${runId}`)}
            home={{
              workspaceName,
              hasIndex,
              branch: git.data?.available ? git.data.branch : undefined,
              changesCount: workspaceChanges.length,
              suggestions,
              onOpenConversation: async (id) => {
                await openConversation(id);
              },
              onSend: (...args: Parameters<typeof send>) => {
                // 空态建议卡片的发送同样受分支切换在途态阻断。
                if (treeSwitchingRef.current) return Promise.resolve();
                return send(...args);
              },
            }}
          />

          <ExtensionSlots area="widget" slots={uiSlots?.widget} />

          <ComposerSeat
            input={input}
            composerRef={composerRef}
            onInputChange={handleComposerChange}
            attachments={attachments}
            uploadingAttachments={uploadingAttachments}
            onAddImages={(files) => void addImageFiles(files)}
            onRemoveAttachment={removeAttachment}
            supportsVision={effectiveSupportsVision}
            pending={pending}
            hasIndex={hasIndex}
            conversationId={conversationId}
            hasConversation={Boolean(conversationId)}
            sendBehavior={sendBehavior}
            queued={queued}
            queuePaused={queuePaused}
            removeQueued={removeQueued}
            onEditQueued={editQueued}
            onPromoteQueued={promoteQueued}
            menu={menu}
            setMenu={setMenu}
            menuIndex={menuIndex}
            setMenuIndex={setMenuIndex}
            menuListRef={menuListRef}
            menuOptions={menuOptions}
            menuTotal={menuTotal}
            addMenuSkills={(skills.data ?? []).map((item) => ({
              name: item.name,
              description: item.description,
            }))}
            onInsertCommand={insertCommand}
            onPickSkill={pickSkill}
            onPickFile={pickFile}
            onOpenSkillDetail={(name) => setSkillDetail(name)}
            onSend={handleSend}
            onSendPlain={handleSend}
            onInterject={() => void interject()}
            onStop={stop}
            promptDialog={promptDialog}
            onPromptDialogChange={setPromptDialog}
            onSubmitPrompt={submitPrompt}
            activeMode={composerMode}
            onClearMode={handleClearMode}
            usedPct={usedPct}
            modelLabel={effectiveModelLabel}
            activeProfileId={effectiveProfileId}
            llmProfiles={aiConfig.data?.llm_profiles ?? []}
            registryGroups={aiRegistry.data?.groups}
            thinkingLevel={effectiveThinkingLevel}
            supportedThinkingLevels={effectiveSupportedThinkingLevels}
            onSelectModel={(profileId, provider, modelId, nextThinking) => {
              if (conversationId && typeof api.updateConversationModel === "function") {
                switchConversationModel.mutate({
                  targetConversationId: conversationId,
                  profileId,
                  provider,
                  modelId,
                  thinkingLevel: nextThinking,
                });
                return;
              }
              switchChatModel.mutate({
                profileId,
                provider,
                modelId,
                thinkingLevel: nextThinking,
              });
            }}
            onSelectThinkingLevel={(level) => {
              if (
                conversationId &&
                typeof api.updateConversationModel === "function" &&
                effectiveModelLabel
              ) {
                switchConversationModel.mutate({
                  targetConversationId: conversationId,
                  profileId: effectiveProfileId ?? "",
                  provider: effectiveProvider ?? "",
                  modelId: effectiveModelLabel,
                  thinkingLevel: level,
                  silent: true,
                });
                return;
              }
              switchChatModel.mutate({
                profileId: aiConfig.data?.llm?.profile_id ?? "",
                provider: aiConfig.data?.llm?.provider ?? "",
                modelId: aiConfig.data?.llm?.model ?? "",
                thinkingLevel: level,
                silent: true,
              });
            }}
            onSelectModelThinkingLevel={(profileId, provider, modelId, level, isActive) => {
              if (
                isActive &&
                conversationId &&
                typeof api.updateConversationModel === "function"
              ) {
                switchConversationModel.mutate({
                  targetConversationId: conversationId,
                  profileId,
                  provider,
                  modelId,
                  thinkingLevel: level,
                  silent: true,
                });
                return;
              }
              switchChatModel.mutate({
                profileId,
                provider,
                modelId,
                thinkingLevel: level,
                activate: isActive,
                silent: true,
              });
            }}
            onRefreshModels={() => refreshRegistry.mutate({ silent: true })}
            refreshingModels={refreshRegistry.isPending}
            onOpenContext={() => setContextOpen(true)}
            onOpenModelSettings={() => openSettings("ai")}
          />
          <ExtensionSlots area="footer" slots={uiSlots?.footer} />
        </>
      )}

      <Modal
        open={contextOpen}
        onOpenChange={setContextOpen}
        title={t("chat.contextTitle")}
        description={t("chat.contextApprox")}
      >
        {context.data ? (
          <ContextBreakdown stats={context.data} />
        ) : (
          <p className="text-meta text-slate-500">{t("chat.contextEmpty")}</p>
        )}
      </Modal>

      <Modal
        open={Boolean(skillDetail)}
        onOpenChange={(value) => !value && setSkillDetail(null)}
        title={skillDetail ? `/${skillDetail}` : t("chat.skillDetail")}
        description={skillInfo.data?.description}
      >
        {skillInfo.data ? (
          <div className="space-y-2">
            <div className="flex flex-wrap gap-1">
              <Badge>{skillInfo.data.source}</Badge>
              {skillInfo.data.allowed_tools.length ? (
                skillInfo.data.allowed_tools.map((tool) => <Badge key={tool}>{tool}</Badge>)
              ) : (
                <Badge>{t("set.skillToolsValue")}</Badge>
              )}
              {skillInfo.data.context ? <Badge>{skillInfo.data.context}</Badge> : null}
            </div>
            <div className="break-all font-mono text-micro text-slate-600">
              {skillInfo.data.path}
            </div>
            <pre className="max-h-72 overflow-auto whitespace-pre-wrap rounded-lg border border-line bg-[var(--surface-sunken)] p-3 font-mono text-micro leading-relaxed text-slate-300">
              {skillInfo.data.body}
            </pre>
          </div>
        ) : (
          <p className="text-meta text-slate-500">{t("common.loading")}</p>
        )}
      </Modal>

      <Modal
        open={Boolean(editTarget)}
        onOpenChange={(value) => !value && setEditTarget(null)}
        title={t("chat.editTitle")}
        footer={
          <>
            <Button variant="ghost" onClick={() => setEditTarget(null)}>
              {t("common.cancel")}
            </Button>
            <Button
              disabled={!editText.trim()}
              onClick={() => {
                if (editTarget) {
                  void editMessage(editTarget.id, editText);
                  setEditTarget(null);
                }
              }}
            >
              {t("chat.editSend")}
            </Button>
          </>
        }
      >
        <Textarea
          value={editText}
          onChange={(event) => setEditText(event.target.value)}
          rows={4}
        />
      </Modal>

      <Modal
        open={Boolean(renameTarget)}
        onOpenChange={(value) => !value && setRenameTarget(null)}
        title={t("chat.renameTitle")}
        footer={
          <>
            <Button variant="ghost" onClick={() => setRenameTarget(null)}>
              {t("common.cancel")}
            </Button>
            <Button
              loading={renameSession.isPending}
              disabled={!renameTitle.trim()}
              onClick={() => renameSession.mutate()}
            >
              {t("common.save")}
            </Button>
          </>
        }
      >
        <Input
          value={renameTitle}
          onChange={(event) => setRenameTitle(event.target.value)}
          maxLength={200}
          autoFocus
          onKeyDown={(event) => {
            if (event.key === "Enter" && renameTitle.trim()) {
              event.preventDefault();
              renameSession.mutate();
            }
          }}
        />
      </Modal>

      <Modal
        open={Boolean(rewindTarget)}
        onOpenChange={(value) => {
          if (!value && !rewindPending) setRewindTarget(null);
        }}
        title={t("chat.rewindConfirmTitle")}
        description={t("chat.rewindConfirmDesc")}
        footer={
          <>
            <Button
              variant="ghost"
              disabled={rewindPending}
              onClick={() => setRewindTarget(null)}
            >
              {t("common.cancel")}
            </Button>
            <Button
              variant="primary"
              loading={rewindPending}
              disabled={!rewindTarget || pending}
              onClick={() => {
                if (!rewindTarget || !conversationId || rewindPending) return;
                const snapshot = rewindTarget;
                const targetConv = conversationId;
                const startKey = `${workspaceId}:${targetConv}`;
                setRewindPending(true);
                setTreeSwitching(true);
                void api
                  .switchConversationBranch(
                    workspaceId,
                    targetConv,
                    snapshot.targetEntryId,
                    rewindSummary,
                  )
                  .then(async (result) => {
                    if (sessionKeyRef.current !== startKey) return;
                    setRewindTarget(null);
                    setRewindSummary(false);
                    await queryClient.invalidateQueries({
                      queryKey: ["conversation-tree", workspaceId, targetConv],
                    });
                    await queryClient.invalidateQueries({
                      queryKey: ["context", workspaceId, targetConv],
                    });
                    await queryClient.invalidateQueries({
                      queryKey: ["conversation-trace", workspaceId, targetConv],
                    });
                    await openConversation(result.conversation_id || targetConv);
                    if (snapshot.fillComposer && snapshot.message.content.trim()) {
                      setInput(snapshot.message.content);
                      requestAnimationFrame(() => composerRef.current?.focus());
                    }
                    toast.success(t("chat.rewindSuccess"));
                  })
                  .catch((error: unknown) => {
                    const msg = error instanceof Error ? error.message : String(error);
                    toast.error(t("chat.tree.switchFailed", { message: msg }));
                  })
                  .finally(() => {
                    setRewindPending(false);
                    setTreeSwitching(false);
                  });
              }}
            >
              {t("chat.rewindConfirmAction")}
            </Button>
          </>
        }
      >
        <div className="space-y-3">
          <div className="rounded-lg border border-line bg-[var(--surface-sunken)] px-3 py-2 text-xs text-slate-200">
            <div className="line-clamp-3 whitespace-pre-wrap">
              {rewindTarget?.message.content || t("chat.tree.noPreview")}
            </div>
          </div>
          <label className="flex cursor-pointer items-start gap-2 text-xs text-slate-300">
            <input
              type="checkbox"
              checked={rewindSummary}
              onChange={(event) => setRewindSummary(event.target.checked)}
              className="mt-0.5 accent-[var(--color-accent)]"
            />
            <span>
              <span className="block">{t("chat.tree.summaryToggle")}</span>
              <span className="mt-0.5 block text-micro text-slate-500">
                {t("chat.tree.summaryHint")}
              </span>
            </span>
          </label>
        </div>
      </Modal>

      <Modal
        open={Boolean(deleteTarget)}
        onOpenChange={(value) => {
          if (!value && !deleteSession.isPending) setDeleteTarget(null);
        }}
        title={t("chat.deleteConfirmTitle")}
        footer={
          <>
            <Button
              variant="ghost"
              disabled={deleteSession.isPending}
              onClick={() => setDeleteTarget(null)}
            >
              {t("common.cancel")}
            </Button>
            <Button
              variant="danger"
              loading={deleteSession.isPending}
              disabled={!deleteTarget}
              onClick={() => {
                if (deleteTarget) deleteSession.mutate(deleteTarget.id);
              }}
            >
              {t("chat.deleteSession")}
            </Button>
          </>
        }
      >
        <p className="text-ui leading-relaxed text-slate-300">
          {t("chat.deleteConfirmBody", { title: deleteTarget?.title ?? "" })}
        </p>
      </Modal>
    </aside>
  );
}
