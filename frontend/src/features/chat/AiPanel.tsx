import { useEffect, useMemo, useRef, useState } from "react";
import {
  Activity,
  AlertTriangle,
  Archive,
  ArrowUp,
  ArrowUpRight,
  Bot,
  ChevronRight,
  Database,
  FileCode2,
  FileDiff,
  FlaskConical,
  GitBranch,
  CheckCircle2,
  Clock3,
  Columns2,
  History,
  Loader2,
  MessageSquare,
  MessageSquarePlus,
  Pencil,
  Play,
  Plus,
  RefreshCw,
  Settings2,
  ShieldCheck,
  Sparkles,
  User,
  Workflow,
  Wrench,
  X,
} from "lucide-react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate, useSearchParams } from "react-router-dom";
import { toast } from "sonner";

import { Badge, StatusBadge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Input, Textarea } from "@/components/ui/Field";
import { Markdown } from "@/components/ui/Markdown";
import { Modal } from "@/components/ui/Modal";
import { PaneHeader, PaneHeaderButton } from "@/components/ui/PaneHeader";
import { api } from "@/lib/api";
import { useI18n } from "@/i18n";
import type { Citation } from "@/lib/types";
import { cn, formatDuration, timeAgo } from "@/lib/utils";
import { useChatCommands } from "@/store/chatCommands";
import { useChatDraftStore } from "@/store/chatDraft";
import {
  interactionsFor,
  useChatInteractions,
  type ChatInteractionRecord,
} from "@/store/chatInteractions";
import { useSendBehavior, type SendBehavior } from "@/store/sendBehavior";
import { useSettingsStore } from "@/store/settings";
import { ApprovalModeControl } from "./ApprovalModeControl";
import {
  buildChatSuggestions,
  type SuggestionIcon,
} from "./chatSuggestions";
import { ContextBreakdown } from "./ContextBreakdown";
import { ContextRing } from "./ContextRing";
import { PlanStrip, StatusPopover, latestSteps, latestTodos } from "./TurnContext";
import {
  useChatSession,
  type ChatInteraction,
  type UiMessage,
} from "./useChatSession";

const NEW_DRAFT_KEY = "__new__";
const CHAT_READ_KEY = "codehive-chat-read";

const SUGGESTION_ICONS: Record<SuggestionIcon, typeof Sparkles> = {
  changes: FileDiff,
  file: FileCode2,
  test: FlaskConical,
  branch: GitBranch,
  recent: MessageSquare,
  overview: Sparkles,
  entry: FileCode2,
  flow: Workflow,
};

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
  reviewMode,
  onToggleReview,
  onClose,
}: {
  workspaceId: string;
  workspaceName?: string;
  hasIndex: boolean;
  width: number;
  open: boolean;
  reviewMode: boolean;
  onToggleReview: () => void;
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
  const [contextOpen, setContextOpen] = useState(false);
  const [skillDetail, setSkillDetail] = useState<string | null>(null);
  const [renameTarget, setRenameTarget] = useState<{ id: string; title: string } | null>(null);
  const [renameTitle, setRenameTitle] = useState("");
  const [editTarget, setEditTarget] = useState<UiMessage | null>(null);
  const [editText, setEditText] = useState("");
  const {
    messages,
    input,
    setInput,
    pending,
    queued,
    removeQueued,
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
  } = useChatSession(workspaceId, activePath);

  const [answer, setAnswer] = useState("");
  const [planOpen, setPlanOpen] = useState(false);
  const [statusOpen, setStatusOpen] = useState(false);
  const plan = useMemo(() => latestTodos(messages), [messages]);
  const runtimeSteps = useMemo(() => latestSteps(messages), [messages]);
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
  }, [workspaceId]);

  useEffect(() => {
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
    refetchInterval: 5_000,
  });
  const mcpServers = useQuery({
    queryKey: ["mcp", workspaceId],
    queryFn: () => api.mcpServers(workspaceId),
    enabled: open,
    staleTime: 60_000,
  });
  // 稳定数组身份，避免下方 useMemo 每次渲染都重算（react-hooks/exhaustive-deps）。
  const workspaceChanges = useMemo(
    () => (git.data?.available ? git.data.changes : []),
    [git.data],
  );
  const runtimeTests = useMemo(
    () => (Array.isArray(liveTests.data) ? liveTests.data : []),
    [liveTests.data],
  );
  const runtimeServers = Array.isArray(mcpServers.data) ? mcpServers.data : [];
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
      if (id === conversationId) startNewSession();
      queryClient.invalidateQueries({ queryKey: ["conversations", workspaceId] });
    },
    onError: (error: Error) =>
      toast.error(t("chat.archiveFailed"), { description: error.message }),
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

  const startChangeRun = useMutation({
    mutationFn: (goal: string) =>
      api.createRun(workspaceId, {
        goal,
        task_type: "change",
        agent_mode: "multi",
        conversation_id: conversationId ?? undefined,
        attach_conversation: true,
      }),
    onSuccess: (run) => {
      toast.success(t("chat.runSubmitted"), {
        description: t("chat.runSubmittedHint"),
      });
      setInput("");
      if (run.conversation_id) void openConversation(run.conversation_id);
      queryClient.invalidateQueries({ queryKey: ["conversations", workspaceId] });
    },
    onError: (error: Error) =>
      toast.error(t("chat.runFailed"), { description: error.message }),
  });

  const usedTokens = context.data?.used ?? 0;
  const contextLimit = context.data?.limit ?? 1_000_000;
  const usedPct = contextLimit ? Math.min(100, (usedTokens / contextLimit) * 100) : 0;

  const [menu, setMenu] = useState<{ kind: "skill" | "file"; query: string } | null>(null);
  const [menuIndex, setMenuIndex] = useState(0);
  const menuListRef = useRef<HTMLDivElement>(null);
  const skills = useQuery({
    queryKey: ["skills", workspaceId],
    queryFn: () => api.skills(workspaceId!),
    enabled: Boolean(workspaceId) && menu?.kind === "skill",
    staleTime: 60_000,
  });
  const mentionFiles = useQuery({
    queryKey: ["mention-files", workspaceId, menu?.query],
    queryFn: () => api.files(workspaceId!, menu?.query ?? "", 8),
    enabled: Boolean(workspaceId) && menu?.kind === "file" && (menu?.query.length ?? 0) > 0,
  });

  // Follow the stream only while the reader is already at the bottom, so
  // scrolling back through history isn't yanked away by new tokens.
  useEffect(() => {
    const scroller = scrollerRef.current;
    if (!scroller) return;
    if (restoreScrollRef.current) {
      const key = restoreScrollRef.current;
      restoreScrollRef.current = null;
      scroller.scrollTop = scrollPositionsRef.current[key] ?? scroller.scrollHeight;
      return;
    }
    const nearBottom =
      scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 140;
    if (nearBottom) scroller.scrollTop = scroller.scrollHeight;
  }, [messages]);

  const openCitation = (citation: Citation) => {
    navigate(
      `/w/${workspaceId}/code?path=${encodeURIComponent(citation.path)}&line=${citation.start_line}`,
    );
  };

  const handleScroll = () => {
    const key = conversationId ?? NEW_DRAFT_KEY;
    scrollPositionsRef.current[key] = scrollerRef.current?.scrollTop ?? 0;
  };

  const switchTab = async (id: string) => {
    if (id === conversationId || pending) return;
    const currentKey = conversationId ?? NEW_DRAFT_KEY;
    draftsRef.current[currentKey] = input;
    scrollPositionsRef.current[currentKey] =
      scrollerRef.current?.scrollTop ?? 0;
    restoreScrollRef.current = id;
    await openConversation(id);
    setInput(draftsRef.current[id] ?? "");
  };

  const closeTab = (id: string) => {
    if (pending && id === conversationId) return;
    const remaining = openTabs.filter((tab) => tab.id !== id);
    setOpenTabs(remaining);
    if (id === conversationId) {
      if (remaining.length) {
        void switchTab(remaining[remaining.length - 1].id);
      } else {
        startNewSession();
      }
    }
  };

  const handleNewSession = () => {
    const currentKey = conversationId ?? NEW_DRAFT_KEY;
    draftsRef.current[currentKey] = input;
    scrollPositionsRef.current[currentKey] =
      scrollerRef.current?.scrollTop ?? 0;
    startNewSession();
  };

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
    const skill = /^\/([\w-]*)$/.exec(before);
    if (skill) {
      setMenu({ kind: "skill", query: skill[1] });
      return;
    }
    const file = /(?:^|\s)@([\w./-]*)$/.exec(before);
    if (file) {
      setMenu({ kind: "file", query: file[1] });
      return;
    }
    setMenu(null);
  };

  const pickSkill = (name: string) => {
    setInput(`/${name} `);
    setMenu(null);
  };

  const pickFile = (path: string) => {
    setInput((value) => value.replace(/@([\w./-]*)$/, `@${path} `));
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
      if (target.closest("[data-skill-trigger]")) return;
      setMenu(null);
    };
    window.addEventListener("mousedown", close);
    return () => window.removeEventListener("mousedown", close);
  }, [menu]);

  const skillChoices = [
    { name: "remember", description: t("chat.commandRemember") },
    { name: "memory", description: t("chat.commandMemory") },
    ...(skills.data ?? []),
  ].filter((skill) => skill.name.toLowerCase().includes(menu?.query.toLowerCase() ?? ""));

  const menuTotal =
    menu?.kind === "skill"
      ? skillChoices.length
      : menu?.kind === "file"
        ? (mentionFiles.data ?? []).length
        : 0;

  const menuOptions =
    menu?.kind === "skill"
      ? skillChoices.slice(0, 30)
      : menu?.kind === "file"
        ? (mentionFiles.data ?? []).slice(0, 8)
        : [];

  return (
    <aside
      className={cn(
        "ai-panel relative min-h-0 shrink-0 flex-col overflow-hidden rounded-xl border border-line bg-ink-900/40",
        open ? "flex" : "hidden",
      )}
      style={{ width }}
      aria-label={t("panel.assistant")}
    >
      <PaneHeader
        icon={<Sparkles className="h-3.5 w-3.5 text-accent" />}
        title={workspaceName ?? t("panel.assistant")}
        titleClassName="text-slate-200"
        actions={
          <>
            <PaneHeaderButton
              label={t("chat.statusTitle")}
              onClick={() => setStatusOpen((value) => !value)}
              pressed={statusOpen}
            >
              <Activity className="h-3.5 w-3.5" />
            </PaneHeaderButton>
            <PaneHeaderButton
              label={t(reviewMode ? "chat.reviewExit" : "chat.reviewEnter")}
              ariaLabel={t("chat.review")}
              onClick={onToggleReview}
              pressed={reviewMode}
            >
              <Columns2 className="h-3.5 w-3.5" />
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

      {statusOpen ? (
        <>
          <div
            className="absolute inset-x-0 bottom-0 top-9 z-10"
            onClick={() => setStatusOpen(false)}
          />
          <StatusPopover
            changes={workspaceChanges}
            branch={git.data?.branch}
            steps={runtimeSteps}
            tests={runtimeTests}
            servers={runtimeServers}
            onOpenChange={(change) => {
              setStatusOpen(false);
              navigate(
                `/w/${workspaceId}/code?path=${encodeURIComponent(change.path)}&diff=1`,
              );
            }}
            onOpenTests={() => {
              setStatusOpen(false);
              navigate(`/w/${workspaceId}/tests`);
            }}
          />
        </>
      ) : null}

      {historyOpen ? (
        <div className="absolute inset-x-2 top-9 z-20 max-h-64 overflow-y-auto rounded-lg border border-line bg-ink-900 p-1 shadow-xl">
          <div className="sticky top-0 z-10 bg-ink-900 px-1 pb-1.5 pt-1">
            <Input
              value={conversationQuery}
              onChange={(event) => setConversationQuery(event.target.value)}
              placeholder={t("chat.searchSessions")}
              className="h-7 text-micro"
            />
          </div>
          {conversations.data?.length ? (
            conversations.data.map((item) => (
              <div
                key={item.id}
                className={cn(
                  "group flex items-center gap-1 rounded-md transition",
                  conversationId === item.id
                    ? "bg-accent/10 text-accent-soft"
                    : "text-slate-400 hover:bg-white/[0.05] hover:text-slate-200",
                )}
              >
                <button
                  type="button"
                  onClick={() => {
                    void switchTab(item.id);
                    setHistoryOpen(false);
                  }}
                  className="flex min-w-0 flex-1 items-center gap-2 px-2 py-1.5 text-left text-meta"
                >
                  <span className="min-w-0 flex-1 truncate">{item.title}</span>
                  <span className="shrink-0 font-mono text-tiny text-slate-600">
                    {timeAgo(item.updated_at)}
                  </span>
                </button>
                <button
                  type="button"
                  title={t("chat.rename")}
                  aria-label={t("chat.rename")}
                  onClick={() => {
                    setRenameTarget({ id: item.id, title: item.title });
                    setRenameTitle(item.title);
                  }}
                  className="rounded p-1 text-slate-600 opacity-0 transition hover:text-slate-200 group-hover:opacity-100"
                >
                  <Pencil className="h-3 w-3" />
                </button>
                <button
                  type="button"
                  title={t("chat.archive")}
                  aria-label={t("chat.archive")}
                  disabled={archiveSession.isPending}
                  onClick={() => archiveSession.mutate(item.id)}
                  className="mr-1 rounded p-1 text-slate-600 opacity-0 transition hover:text-slate-200 group-hover:opacity-100 disabled:opacity-40"
                >
                  <Archive className="h-3 w-3" />
                </button>
              </div>
            ))
          ) : (
            <p className="px-2 py-3 text-center text-micro text-slate-600">
              {t("chat.noHistory")}
            </p>
          )}
          {(conversations.data?.length ?? 0) >= conversationLimit ? (
            <button
              type="button"
              onClick={loadMoreConversations}
              className="w-full rounded-md px-2 py-1.5 text-center text-micro text-slate-500 transition hover:bg-white/[0.05]"
            >
              {t("chat.loadMore")}
            </button>
          ) : null}
        </div>
      ) : null}

      {openTabs.length ? (
        <div className="flex h-8 shrink-0 items-stretch overflow-x-auto border-b border-line bg-ink-900/40">
          {openTabs.map((tab) => {
            const active = tab.id === conversationId;
            const item = conversationById.get(tab.id);
            const unread =
              !active &&
              Boolean(item && item.updated_at !== readMapRef.current[tab.id]);
            return (
              <div
                key={tab.id}
                className={cn(
                  "group flex max-w-[170px] shrink-0 items-center border-r border-line px-2 text-meta transition",
                  active
                    ? "bg-accent/[0.08] text-accent-soft"
                    : "text-slate-500 hover:text-slate-300",
                )}
              >
                <button
                  type="button"
                  onClick={() => void switchTab(tab.id)}
                  disabled={pending}
                  title={pending ? t("chat.tabPendingHint") : tab.title}
                  className="flex min-w-0 flex-1 items-center gap-1.5 text-left disabled:cursor-not-allowed"
                >
                  {pending && active ? (
                    <Loader2 className="h-3 w-3 shrink-0 animate-spin" />
                  ) : unread ? (
                    <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-accent" />
                  ) : null}
                  <span className="truncate">{tab.title}</span>
                </button>
                <button
                  type="button"
                  onClick={() => closeTab(tab.id)}
                  disabled={pending && active}
                  title={t("chat.tabClose")}
                  aria-label={t("chat.tabClose")}
                  className={cn(
                    "ml-0.5 shrink-0 rounded p-0.5 text-slate-600 opacity-0 transition hover:text-slate-200 group-hover:opacity-100 disabled:opacity-30",
                    active && "opacity-100",
                  )}
                >
                  <X className="h-3 w-3" />
                </button>
              </div>
            );
          })}
          <button
            type="button"
            onClick={handleNewSession}
            title={t("chat.newSession")}
            aria-label={t("chat.newSession")}
            className="flex w-8 shrink-0 items-center justify-center text-slate-600 transition hover:text-slate-200"
          >
            <Plus className="h-3.5 w-3.5" />
          </button>
        </div>
      ) : null}

      <PlanStrip
        todos={plan.todos}
        open={planOpen}
        onToggle={() => setPlanOpen((value) => !value)}
      />
      <div
        ref={scrollerRef}
        onScroll={handleScroll}
        className="min-h-0 flex-1 overflow-y-auto px-3 py-3"
      >
        {messages.length === 0 &&
        storedInteractions.length === 0 &&
        !interaction ? (
          <div className="flex h-full flex-col justify-center gap-3">
            <div className="relative overflow-hidden rounded-xl border border-line bg-gradient-to-br from-accent/[0.10] via-ink-900/30 to-transparent p-3">
              <div className="pointer-events-none absolute -right-6 -top-8 h-24 w-24 rounded-full bg-accent/10 blur-2xl" />
              <div className="relative flex items-start gap-2.5">
                <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-accent/25 bg-accent/10">
                  <Sparkles className="h-4 w-4 text-accent" />
                </div>
                <div className="min-w-0">
                  <div className="truncate text-ui font-medium text-slate-100">
                    {workspaceName ?? t("panel.assistant")}
                  </div>
                  <div className="mt-0.5 text-micro text-slate-500">
                    {t("chat.homeTagline")}
                  </div>
                </div>
              </div>
              <div className="relative mt-3 flex flex-wrap items-center gap-1">
                {git.data?.available && git.data.branch ? (
                  <span className="inline-flex min-w-0 items-center gap-1 rounded-full border border-line bg-ink-950/40 px-1.5 py-0.5 font-mono text-tiny text-slate-400">
                    <GitBranch className="h-2.5 w-2.5 shrink-0" />
                    <span className="max-w-[110px] truncate">{git.data.branch}</span>
                  </span>
                ) : null}
                {workspaceChanges.length ? (
                  <span className="inline-flex items-center gap-1 rounded-full border border-line bg-ink-950/40 px-1.5 py-0.5 font-mono text-tiny text-slate-400">
                    <FileDiff className="h-2.5 w-2.5" />
                    {t("chat.changesCount", { count: workspaceChanges.length })}
                  </span>
                ) : null}
                <span
                  className={cn(
                    "inline-flex items-center gap-1 rounded-full border px-1.5 py-0.5 font-mono text-tiny",
                    hasIndex
                      ? "border-line bg-ink-950/40 text-slate-400"
                      : "border-amber/30 bg-amber/10 text-amber",
                  )}
                >
                  <Database className="h-2.5 w-2.5" />
                  {hasIndex ? t("chat.indexed") : t("chat.notIndexed")}
                </span>
              </div>
            </div>

            <div>
              <div className="mono-label mb-1.5">{t("chat.suggested")}</div>
              <div className="space-y-1.5">
                {suggestions.map((suggestion) => {
                  const Icon = SUGGESTION_ICONS[suggestion.icon];
                  return (
                    <button
                      key={suggestion.id}
                      type="button"
                      onClick={() => {
                        if (suggestion.conversationId) {
                          void openConversation(suggestion.conversationId);
                          return;
                        }
                        void send(suggestion.text);
                      }}
                      disabled={
                        pending || (!hasIndex && !suggestion.conversationId)
                      }
                      className="group flex w-full items-start gap-2 rounded-lg border border-line bg-white/[0.02] px-2.5 py-2 text-left transition hover:border-accent/30 hover:bg-accent/[0.04] disabled:opacity-40"
                    >
                      <Icon className="mt-0.5 h-3.5 w-3.5 shrink-0 text-slate-600 transition group-hover:text-accent" />
                      <span className="min-w-0 flex-1 text-meta leading-snug text-slate-300 transition group-hover:text-slate-200">
                        {suggestion.text}
                      </span>
                      <ArrowUpRight className="mt-0.5 h-3 w-3 shrink-0 text-slate-700 transition group-hover:text-accent" />
                    </button>
                  );
                })}
              </div>
            </div>
            <p className="text-tiny leading-relaxed text-slate-600">
              {t("chat.homeHint")}
            </p>
          </div>
        ) : (
          <div className="space-y-4">
            {messages.map((message, index) => (
              <MessageRow
                key={message.id}
                message={message}
                onCitation={openCitation}
                hideTodos={index === plan.index}
                onEdit={
                  message.role === "user" && !pending
                    ? () => {
                        setEditTarget(message);
                        setEditText(message.content);
                      }
                    : undefined
                }
                onRegenerate={
                  message.role === "assistant" &&
                  index === messages.length - 1 &&
                  !message.streaming &&
                  !pending
                    ? () => void regenerate()
                    : undefined
                }
                onOpenFile={(path) =>
                  navigate(
                    `/w/${workspaceId}/code?path=${encodeURIComponent(path)}&diff=1`,
                  )
                }
                onOpenRun={(runId) => navigate(`/w/${workspaceId}/runs/${runId}`)}
              />
            ))}
            {storedInteractions.map((item) => (
              <ResolvedInteraction key={item.id} interaction={item} />
            ))}
            {interaction ? (
              <InlineInteraction
                interaction={interaction}
                answer={answer}
                setAnswer={setAnswer}
                onResolve={resolveInteraction}
              />
            ) : null}
          </div>
        )}
      </div>

      <div className="shrink-0 border-t border-line p-2">
        <div className="relative rounded-2xl border border-line bg-ink-950/60 p-2 transition focus-within:border-accent/35">
          {menu ? (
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
                          "flex items-center rounded-md transition hover:bg-white/[0.05]",
                          index === menuIndex && "bg-white/[0.06]",
                        )}
                      >
                        <button
                          type="button"
                          data-menu-index={index}
                          onClick={() => pickSkill(skill.name)}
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
                              setSkillDetail(skill.name);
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
                      onClick={() => pickFile(file.path)}
                      className={cn(
                        "flex w-full items-center gap-2 rounded-md px-1.5 py-1 text-left transition hover:bg-white/[0.05]",
                        index === menuIndex && "bg-white/[0.06]",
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
          <Textarea
            ref={composerRef}
            value={input}
            onChange={(event) => {
              setInput(event.target.value);
              updateMenu(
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
                  if (menu.kind === "skill") {
                    pickSkill((option as { name: string }).name);
                  } else {
                    pickFile((option as { path: string }).path);
                  }
                  return;
                }
              }
              if (event.nativeEvent.isComposing) return;
              if (event.key === "Enter" && !event.shiftKey) {
                event.preventDefault();
                setMenu(null);
                if (!pending) {
                  void send();
                  return;
                }
                const secondary = event.ctrlKey || event.metaKey;
                const mode: SendBehavior = secondary
                  ? sendBehavior === "queue"
                    ? "interject"
                    : "queue"
                  : sendBehavior;
                if (mode === "queue") {
                  void send();
                } else {
                  void interject();
                }
              }
            }}
            rows={2}
            placeholder={
              !hasIndex
                ? t("chat.placeholderNoIndex")
                : pending
                  ? t("chat.queueInterjectPlaceholder")
                  : t("chat.composerPlaceholder")
            }
            disabled={!hasIndex}
            className="min-h-[56px] resize-none border-0 bg-transparent px-1 py-1 text-ui focus:ring-0"
          />
          <div className="mt-1 flex items-center gap-1.5">
            <button
              type="button"
              data-skill-trigger
              onClick={() => {
                setMenu((current) =>
                  current?.kind === "skill" ? null : { kind: "skill", query: "" },
                );
                composerRef.current?.focus();
              }}
              title={t("chat.skillMenu")}
              aria-label={t("chat.skillMenu")}
              className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full border border-line text-slate-500 transition hover:border-line-strong hover:text-slate-200"
            >
              <Plus className="h-3.5 w-3.5" />
            </button>
            <ApprovalModeControl />
            <div className="ml-auto flex min-w-0 items-center gap-1.5">
              <button
                type="button"
                onClick={() => setContextOpen(true)}
                title={`${t("chat.contextTitle")} · ${
                  conversationId ? `${usedPct.toFixed(1)}%` : "—"
                }`}
                aria-label={t("chat.contextTitle")}
                className="hidden shrink-0 items-center rounded p-0.5 transition hover:bg-white/[0.06] sm:inline-flex"
              >
                <ContextRing pct={conversationId ? usedPct : 0} size={12} />
              </button>
              <button
                type="button"
                onClick={() => openSettings("ai")}
                title={t("chat.modelSettings")}
                aria-label={t("chat.modelSettings")}
                className="hidden min-w-0 items-center gap-0.5 font-mono text-tiny text-slate-500 transition hover:text-slate-200 sm:flex"
              >
                <span className="max-w-[130px] truncate">
                  {aiConfig.data?.llm?.model || "—"}
                </span>
                <ChevronRight className="h-3 w-3 shrink-0 rotate-90 text-slate-600" />
              </button>
              {pending ? (
                <>
                  <Button
                    size="sm"
                    variant="secondary"
                    className="h-6 px-2 text-micro"
                    onClick={stop}
                  >
                    {t("chat.stop")}
                  </Button>
                  <Button
                    size="sm"
                    variant={sendBehavior === "queue" ? "primary" : "secondary"}
                    className="h-6 px-2 text-micro"
                    onClick={() => void send()}
                    disabled={!input.trim()}
                    title={t("chat.queueAction")}
                    aria-label={t("chat.queueAction")}
                  >
                    <Clock3 className="h-2.5 w-2.5" />
                  </Button>
                  <Button
                    size="sm"
                    variant={sendBehavior === "interject" ? "primary" : "secondary"}
                    className="h-6 px-2 text-micro"
                    onClick={() => void interject()}
                    disabled={!input.trim() || !conversationId}
                    title={t("chat.interjectHint")}
                    aria-label={t("chat.interjectAction")}
                  >
                    <MessageSquarePlus className="h-2.5 w-2.5" />
                  </Button>
                </>
              ) : (
                <Button
                  size="sm"
                  variant="secondary"
                  className="h-6 px-2 text-micro"
                  onClick={() => startChangeRun.mutate(input.trim())}
                  loading={startChangeRun.isPending}
                  disabled={!hasIndex || !input.trim() || startChangeRun.isPending}
                  title={t("chat.runHint")}
                  aria-label={t("chat.runHint")}
                >
                  {startChangeRun.isPending ? null : <Play className="h-2.5 w-2.5" />}
                </Button>
              )}
              <button
                type="button"
                onClick={() => void send()}
                disabled={!hasIndex || !input.trim() || startChangeRun.isPending}
                title={t("chat.send")}
                aria-label={t("chat.send")}
                className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-accent text-ink-950 transition hover:bg-accent-soft disabled:cursor-not-allowed disabled:opacity-40"
              >
                <ArrowUp className="h-3.5 w-3.5" />
              </button>
            </div>
          </div>
        </div>
      </div>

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
            <pre className="max-h-72 overflow-auto whitespace-pre-wrap rounded-lg border border-line bg-ink-950/60 p-3 font-mono text-micro leading-relaxed text-slate-300">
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
    </aside>
  );
}

function changedFileTone(status: string) {
  const code = status[0] ?? "M";
  if (status === "??" || code === "A") return "text-mint";
  if (code === "D") return "text-rose";
  if (code === "R" || code === "C") return "text-accent-soft";
  return "text-amber";
}

function MessageRow({
  message,
  onCitation,
  onRegenerate,
  onEdit,
  onOpenFile,
  onOpenRun,
  hideTodos,
}: {
  message: UiMessage;
  onCitation: (citation: Citation) => void;
  onRegenerate?: () => void;
  onEdit?: () => void;
  onOpenFile?: (path: string) => void;
  onOpenRun?: (runId: string) => void;
  hideTodos?: boolean;
}) {
  const { t } = useI18n();
  const [stepsOpen, setStepsOpen] = useState(false);
  const stepSummary = useMemo(() => {
    const counts = new Map<string, number>();
    for (const step of message.steps ?? []) {
      counts.set(step.tool, (counts.get(step.tool) ?? 0) + 1);
    }
    return [...counts.entries()]
      .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
      .slice(0, 3)
      .map(([tool, count]) => (count > 1 ? `${tool} ×${count}` : tool))
      .join(" · ");
  }, [message.steps]);
  const runningStep = message.steps?.find((step) => step.status === "running");

  if (message.role === "user") {
    return (
      <div className="group">
        <div
          data-testid="user-message"
          className="rounded-xl border border-accent/15 border-l-2 border-l-accent/60 bg-accent/[0.06] px-2.5 py-2"
        >
          <div className="mb-1 flex items-center gap-1.5">
            <User className="h-2.5 w-2.5 shrink-0 text-accent-soft/80" />
            <span className="font-mono text-tiny uppercase tracking-[0.12em] text-accent-soft/80">
              {t("chat.you")}
            </span>
            {onEdit ? (
              <button
                type="button"
                onClick={onEdit}
                title={t("chat.editMessage")}
                aria-label={t("chat.editMessage")}
                className="ml-auto rounded-md p-0.5 text-slate-600 opacity-0 transition hover:text-slate-200 group-hover:opacity-100"
              >
                <Pencil className="h-3 w-3" />
              </button>
            ) : null}
          </div>
          <div className="whitespace-pre-wrap text-ui leading-relaxed text-slate-100">
            {message.content}
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="flex gap-2">
      <div className="mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-md border border-accent/20 bg-accent/10">
        <Bot className="h-3 w-3 text-accent" />
      </div>
      <div className="min-w-0 flex-1">
        {message.agentRunId ? (
          <div className="mb-2 flex flex-wrap items-center gap-2 rounded-lg border border-accent/20 bg-accent/[0.04] px-2 py-1">
            <Workflow className="h-3 w-3 shrink-0 text-accent" />
            <span className="font-mono text-tiny uppercase tracking-[0.1em] text-accent-soft">
              {t("chat.runMessage")}
            </span>
            <StatusBadge status={message.runStatus ?? "pending"} />
            {onOpenRun ? (
              <button
                type="button"
                onClick={() => onOpenRun(message.agentRunId!)}
                className="ml-auto inline-flex items-center gap-0.5 text-tiny text-slate-500 transition hover:text-accent-soft"
              >
                {t("chat.openRun")}
                <ArrowUpRight className="h-2.5 w-2.5" />
              </button>
            ) : null}
          </div>
        ) : null}
        {message.todos?.length && !hideTodos ? (
          <div className="mb-2 space-y-1 rounded-lg border border-line bg-white/[0.02] p-2">
            {message.todos.map((item, index) => (
              <div key={index} className="flex items-start gap-1.5 text-micro leading-relaxed">
                <span
                  className={cn(
                    "mt-0.5 h-2 w-2 shrink-0 rounded-full border",
                    item.status === "completed"
                      ? "border-mint bg-mint"
                      : item.status === "in_progress"
                        ? "border-accent bg-accent/40"
                        : "border-slate-600",
                  )}
                />
                <span
                  className={cn(
                    item.status === "completed" ? "text-slate-600 line-through" : "text-slate-300",
                  )}
                >
                  {item.content}
                </span>
              </div>
            ))}
          </div>
        ) : null}
        {message.steps?.length ? (
          <div className="mb-2">
            <button
              type="button"
              onClick={() => setStepsOpen((value) => !value)}
              aria-expanded={stepsOpen}
              aria-label={t("chat.toggleSteps")}
              className="flex w-full items-center gap-1.5 rounded-md border border-line bg-white/[0.02] px-2 py-1 text-left font-mono text-tiny text-slate-500 transition hover:border-accent/25 hover:text-slate-300"
            >
              {runningStep ? (
                <Loader2 className="h-2.5 w-2.5 shrink-0 animate-spin text-accent" />
              ) : (
                <Wrench className="h-2.5 w-2.5 shrink-0" />
              )}
              <span className="shrink-0">
                {t("chat.turnSteps", { count: message.steps.length })}
              </span>
              {stepSummary ? (
                <>
                  <span className="text-slate-700">·</span>
                  <span className="min-w-0 flex-1 truncate">{stepSummary}</span>
                </>
              ) : (
                <span className="flex-1" />
              )}
              <ChevronRight
                className={cn(
                  "h-3 w-3 shrink-0 transition",
                  stepsOpen && "rotate-90",
                )}
              />
            </button>
            {stepsOpen ? (
              <div className="mt-1 space-y-1.5 rounded-lg border border-line bg-white/[0.02] p-2">
                {message.steps.map((step) => (
                  <div
                    key={step.id}
                    className="flex items-start gap-1.5 text-micro leading-relaxed"
                  >
                    <span
                      className={cn(
                        "mt-0.5 shrink-0",
                        step.status === "running"
                          ? "text-accent"
                          : step.status === "error"
                            ? "text-rose"
                            : "text-slate-600",
                      )}
                    >
                      {step.status === "running" ? (
                        <Loader2 className="h-2.5 w-2.5 animate-spin" />
                      ) : step.status === "error" ? (
                        <AlertTriangle className="h-2.5 w-2.5" />
                      ) : (
                        <CheckCircle2 className="h-2.5 w-2.5" />
                      )}
                    </span>
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center gap-1 font-mono text-tiny">
                        <span
                          className={cn(
                            step.status === "error"
                              ? "text-rose"
                              : step.status === "running"
                                ? "text-accent"
                                : "text-slate-300",
                          )}
                        >
                          {step.tool}
                        </span>
                        {step.summary ? (
                          <span
                            className="min-w-0 truncate text-slate-500"
                            title={step.summary}
                          >
                            · {step.summary}
                          </span>
                        ) : null}
                      </div>
                      {step.args ? (
                        <div
                          className="mt-0.5 truncate font-mono text-tiny text-slate-600"
                          title={step.args}
                        >
                          {step.args}
                        </div>
                      ) : null}
                    </div>
                  </div>
                ))}
              </div>
            ) : null}
          </div>
        ) : null}
        {message.skill ? (
          <div className="mb-1 inline-flex items-center gap-1 rounded border border-accent/25 bg-accent/10 px-1.5 py-0.5 font-mono text-tiny text-accent-soft">
            <Sparkles className="h-2.5 w-2.5" />
            {message.skill}
          </div>
        ) : null}
        {message.streaming && !message.content ? (
          <div className="flex items-center gap-1.5 text-micro text-slate-500">
            {[0, 1, 2].map((index) => (
              <span
                key={index}
                className="h-1 w-1 animate-bounce rounded-full bg-accent/70"
                style={{ animationDelay: `${index * 120}ms` }}
              />
            ))}
            <span className="ml-0.5">{t("chat.retrieving")}</span>
          </div>
        ) : (
          <Markdown
            content={message.content}
            streaming={message.streaming}
            className={cn(
              "text-ui leading-[1.7]",
              message.failed ? "text-rose" : "text-slate-300",
            )}
          />
        )}
        {message.citations?.length ? (
          <div className="mt-2 flex flex-wrap gap-1">
            {message.citations.map((citation, index) => (
              <button
                key={`${citation.path}-${citation.start_line}-${index}`}
                type="button"
                onClick={() => onCitation(citation)}
                title={t("chat.sources")}
                className="inline-flex max-w-full items-center gap-1 rounded border border-line bg-white/[0.02] px-1.5 py-0.5 font-mono text-tiny text-slate-500 transition hover:border-accent/30 hover:text-accent-soft"
              >
                <span className="truncate">
                  {citation.path.split("/").pop()}:{citation.start_line}
                </span>
              </button>
            ))}
          </div>
        ) : null}
        {message.changedFiles?.length ? (
          <div
            data-testid="turn-changes"
            className="mt-2 rounded-lg border border-line bg-white/[0.02] px-2 py-1.5"
          >
            <div className="flex items-center gap-1 font-mono text-tiny text-slate-500">
              <FileDiff className="h-2.5 w-2.5" />
              {t("chat.turnChanges")}
            </div>
            <div className="mt-1 flex flex-wrap gap-1">
              {message.changedFiles.map((file) => (
                <button
                  key={`${file.path}-${file.status}`}
                  type="button"
                  onClick={() => {
                    if (message.agentRunId && onOpenRun) {
                      onOpenRun(message.agentRunId);
                    } else {
                      onOpenFile?.(file.path);
                    }
                  }}
                  disabled={message.agentRunId ? !onOpenRun : !onOpenFile}
                  title={
                    message.agentRunId
                      ? t("chat.openRunDiff")
                      : t("chat.openDiff")
                  }
                  className="inline-flex max-w-full items-center gap-1 rounded border border-line bg-ink-950/40 px-1.5 py-0.5 font-mono text-tiny transition hover:border-accent/30 disabled:cursor-default"
                >
                  <span className={cn("shrink-0", changedFileTone(file.status))}>
                    {file.status}
                  </span>
                  <span className="max-w-[220px] truncate text-slate-400">
                    {file.path}
                  </span>
                </button>
              ))}
            </div>
          </div>
        ) : null}
        {message.injection?.length ? (
          <div
            className="mt-1.5 flex items-start gap-1 text-micro leading-relaxed text-amber/90"
            title={message.injection.join(", ")}
          >
            <AlertTriangle className="mt-0.5 h-2.5 w-2.5 shrink-0" />
            <span>{t("chat.injection", { count: message.injection.length })}</span>
          </div>
        ) : null}
        {message.unverified?.length ? (
          <div
            className="mt-1.5 flex items-start gap-1 text-micro leading-relaxed text-amber/90"
            title={message.unverified.join(", ")}
          >
            <AlertTriangle className="mt-0.5 h-2.5 w-2.5 shrink-0" />
            <span>{t("chat.unverified", { count: message.unverified.length })}</span>
          </div>
        ) : null}
        {!message.streaming &&
        (message.citations?.length ||
          message.changedFiles?.length ||
          message.elapsedMs) ? (
          <div className="mt-2 flex flex-wrap items-center gap-3 font-mono text-tiny text-slate-600">
            {message.citations?.length ? (
              <span className="flex items-center gap-1">
                <FileCode2 className="h-2.5 w-2.5" />
                {t("chat.turnRefs", { count: message.citations.length })}
              </span>
            ) : null}
            {message.changedFiles?.length ? (
              <span className="flex items-center gap-1">
                <FileDiff className="h-2.5 w-2.5" />
                {t("chat.turnFiles", { count: message.changedFiles.length })}
              </span>
            ) : null}
            {message.elapsedMs ? (
              <span className="flex items-center gap-1">
                <Clock3 className="h-2.5 w-2.5" />
                {formatDuration(message.elapsedMs)}
              </span>
            ) : null}
          </div>
        ) : null}
        {onRegenerate ? (
          <button
            type="button"
            onClick={onRegenerate}
            className="mt-2 inline-flex items-center gap-1 rounded border border-line bg-white/[0.02] px-1.5 py-0.5 text-micro text-slate-500 transition hover:border-accent/30 hover:text-accent-soft"
          >
            <RefreshCw className="h-2.5 w-2.5" />
            {t("chat.regenerate")}
          </button>
        ) : null}
      </div>
    </div>
  );
}

function InlineInteraction({
  interaction,
  answer,
  setAnswer,
  onResolve,
}: {
  interaction: ChatInteraction;
  answer: string;
  setAnswer: (value: string) => void;
  onResolve: (body: { approved?: boolean; answer?: string }) => Promise<void>;
}) {
  const { t } = useI18n();
  if (interaction.kind === "approval") {
    return (
      <div className="rounded-xl border border-amber/30 bg-amber/[0.06] p-3">
        <div className="flex items-center gap-1.5">
          <ShieldCheck className="h-3.5 w-3.5 text-amber" />
          <span className="mono-label text-amber/80">{t("chat.approvalTitle")}</span>
          <span className="ml-auto h-1.5 w-1.5 animate-pulse rounded-full bg-amber" />
        </div>
        <p className="mt-2 text-meta leading-relaxed text-slate-300">
          {t("chat.approvalBody", { tool: interaction.data.tool })}
        </p>
        {interaction.data.args ? (
          <pre className="mt-2 max-h-24 overflow-auto rounded-md border border-line bg-ink-950/70 p-2 font-mono text-tiny text-slate-400">
            {interaction.data.args}
          </pre>
        ) : null}
        <div className="mt-2 flex justify-end gap-2">
          <Button
            size="sm"
            variant="secondary"
            onClick={() => void onResolve({ approved: false })}
          >
            {t("chat.deny")}
          </Button>
          <Button
            size="sm"
            variant="primary"
            onClick={() => void onResolve({ approved: true })}
          >
            {t("chat.allow")}
          </Button>
        </div>
      </div>
    );
  }

  return (
    <div className="rounded-xl border border-accent/25 bg-accent/[0.05] p-3">
      <div className="flex items-center gap-1.5">
        <MessageSquare className="h-3.5 w-3.5 text-accent" />
        <span className="mono-label">{t("chat.questionTitle")}</span>
        <span className="ml-auto h-1.5 w-1.5 animate-pulse rounded-full bg-accent" />
      </div>
      <p className="mt-2 text-meta leading-relaxed text-slate-300">
        {interaction.data.question}
      </p>
      <div className="mt-2 space-y-1">
        {interaction.data.options?.map((option) => (
          <button
            key={option}
            type="button"
            onClick={() => void onResolve({ answer: option })}
            className="w-full rounded-md border border-line bg-white/[0.02] px-2 py-1.5 text-left text-meta text-slate-300 transition hover:border-accent/30 hover:text-slate-100"
          >
            {option}
          </button>
        ))}
      </div>
      {interaction.data.allow_free_text !== false ? (
        <div className="mt-2 flex items-center gap-1.5">
          <Input
            value={answer}
            onChange={(event) => setAnswer(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter" && answer.trim()) {
                event.preventDefault();
                void onResolve({ answer: answer.trim() });
              }
            }}
            placeholder={t("chat.answerPlaceholder")}
            className="h-8 text-meta"
          />
          <Button
            size="sm"
            variant="primary"
            disabled={!answer.trim()}
            onClick={() => void onResolve({ answer: answer.trim() })}
          >
            {t("chat.submit")}
          </Button>
        </div>
      ) : null}
    </div>
  );
}

function ResolvedInteraction({
  interaction,
}: {
  interaction: ChatInteractionRecord;
}) {
  const { t } = useI18n();
  const approval = interaction.kind === "approval";
  const Icon = approval ? ShieldCheck : MessageSquare;

  return (
    <div className="rounded-xl border border-line bg-white/[0.02] p-3">
      <div className="flex items-center gap-1.5">
        <Icon className="h-3.5 w-3.5 text-slate-500" />
        <span className="mono-label">
          {t(approval ? "chat.approvalTitle" : "chat.questionTitle")}
        </span>
        <span className="ml-auto font-mono text-tiny text-slate-600">
          {t("chat.interactionResolved")}
        </span>
      </div>
      {approval ? (
        <>
          <p className="mt-2 text-meta leading-relaxed text-slate-300">
            {t("chat.approvalBody", { tool: interaction.tool ?? "—" })}
          </p>
          {interaction.args ? (
            <pre className="mt-1.5 max-h-24 overflow-auto rounded-md border border-line bg-ink-950/70 p-2 font-mono text-tiny text-slate-400">
              {interaction.args}
            </pre>
          ) : null}
          <p
            className={cn(
              "mt-1.5 text-meta",
              interaction.approved ? "text-mint" : "text-rose",
            )}
          >
            {t(interaction.approved ? "chat.allowed" : "chat.denied")}
          </p>
        </>
      ) : (
        <>
          <p className="mt-2 text-meta leading-relaxed text-slate-300">
            {interaction.question}
          </p>
          <p className="mt-1.5 text-meta text-slate-400">
            {t("chat.answered")}: {interaction.answer ?? "—"}
          </p>
        </>
      )}
    </div>
  );
}
