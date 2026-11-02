import { useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  Archive,
  ArrowUpRight,
  Bot,
  ChevronRight,
  Database,
  FileCode2,
  CheckCircle2,
  Clock3,
  Columns2,
  Gauge,
  History,
  Loader2,
  Pencil,
  Plus,
  RefreshCw,
  Settings2,
  Sparkles,
  User,
  Wrench,
  X,
} from "lucide-react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate, useSearchParams } from "react-router-dom";
import { toast } from "sonner";

import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Input, Textarea } from "@/components/ui/Field";
import { Markdown } from "@/components/ui/Markdown";
import { Modal } from "@/components/ui/Modal";
import { api } from "@/lib/api";
import { useI18n } from "@/i18n";
import type { Citation } from "@/lib/types";
import { cn, formatDuration, timeAgo } from "@/lib/utils";
import { useChatDraftStore } from "@/store/chatDraft";
import { useSettingsStore } from "@/store/settings";
import { ContextBreakdown } from "./ContextBreakdown";
import { ChangesStrip, PlanStrip, latestTodos } from "./TurnContext";
import { useChatSession, type UiMessage } from "./useChatSession";

const SUGGESTION_KEYS = ["chat.suggestion1", "chat.suggestion2", "chat.suggestion3"];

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
  const chatDraft = useChatDraftStore((state) => state.draft);
  const clearChatDraft = useChatDraftStore((state) => state.clearDraft);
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
    conversationId,
    conversations,
    conversationQuery,
    setConversationQuery,
    conversationLimit,
    loadMoreConversations,
    startNewSession,
    openConversation,
    send,
    regenerate,
    editMessage,
    stop,
    interaction,
    resolveInteraction,
  } = useChatSession(workspaceId, activePath);

  const [answer, setAnswer] = useState("");
  const [planOpen, setPlanOpen] = useState(false);
  const plan = useMemo(() => latestTodos(messages), [messages]);

  useEffect(() => {
    setAnswer("");
  }, [interaction?.data.id]);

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
  const workspaceChanges = git.data?.available ? git.data.changes : [];
  const skillInfo = useQuery({
    queryKey: ["skill", workspaceId, skillDetail],
    queryFn: () => api.skill(workspaceId, skillDetail!),
    enabled: Boolean(workspaceId && skillDetail),
  });
  const archiveSession = useMutation({
    mutationFn: (id: string) => api.archiveConversation(workspaceId, id),
    onSuccess: (_data, id) => {
      toast.success(t("chat.archived"));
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
    const nearBottom =
      scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 140;
    if (nearBottom) scroller.scrollTop = scroller.scrollHeight;
  }, [messages]);

  const openCitation = (citation: Citation) => {
    navigate(
      `/w/${workspaceId}/code?path=${encodeURIComponent(citation.path)}&line=${citation.start_line}`,
    );
  };

  const updateMenu = (value: string, caret: number) => {
    const before = value.slice(0, caret);
    const skill = /^\/([\w-]*)$/.exec(before);
    if (skill) {
      setMenu({ kind: "skill", query: skill[1] });
      return;
    }
    const file = /(?:^|\s)@([\w./\-]*)$/.exec(before);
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
    setInput((value) => value.replace(/@([\w./\-]*)$/, `@${path} `));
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
        "relative min-h-0 shrink-0 flex-col overflow-hidden rounded-xl border border-line bg-ink-900/40",
        open ? "flex" : "hidden",
      )}
      style={{ width }}
      aria-label={t("panel.assistant")}
    >
      <div className="flex h-9 shrink-0 items-center gap-1.5 border-b border-line px-2.5">
        <Sparkles className="h-3.5 w-3.5 text-accent" />
        <span className="text-meta text-slate-200">{t("panel.assistant")}</span>
        <div className="ml-auto flex items-center gap-0.5">
          <button
            type="button"
            onClick={() => setContextOpen(true)}
            title={t("chat.contextTitle")}
            aria-label={t("chat.contextTitle")}
            className="flex items-center gap-1 rounded p-1 text-slate-600 transition hover:text-slate-200"
          >
            <Gauge className="h-3.5 w-3.5" />
            <span className="font-mono text-tiny text-slate-500">
              {conversationId ? `${usedPct.toFixed(1)}%` : "—"}
            </span>
          </button>
          <button
            type="button"
            onClick={onToggleReview}
            title={t(reviewMode ? "chat.reviewExit" : "chat.reviewEnter")}
            aria-label={t("chat.review")}
            aria-pressed={reviewMode}
            className={cn(
              "rounded p-1 transition",
              reviewMode
                ? "bg-accent/10 text-accent"
                : "text-slate-600 hover:text-slate-200",
            )}
          >
            <Columns2 className="h-3.5 w-3.5" />
          </button>
          <button
            type="button"
            onClick={() => setHistoryOpen((value) => !value)}
            title={t("chat.history")}
            aria-label={t("chat.history")}
            aria-pressed={historyOpen}
            className="rounded p-1 text-slate-600 transition hover:text-slate-200"
          >
            <History className="h-3.5 w-3.5" />
          </button>
          <button
            type="button"
            onClick={() => openSettings("ai")}
            title={t("chat.settings")}
            aria-label={t("chat.settings")}
            className="rounded p-1 text-slate-600 transition hover:text-slate-200"
          >
            <Settings2 className="h-3.5 w-3.5" />
          </button>
          <button
            type="button"
            onClick={startNewSession}
            title={t("chat.newSession")}
            aria-label={t("chat.newSession")}
            className="rounded p-1 text-slate-600 transition hover:text-slate-200"
          >
            <Plus className="h-3.5 w-3.5" />
          </button>
          <button
            type="button"
            onClick={onClose}
            title={t("common.close")}
            aria-label={t("common.close")}
            className="rounded p-1 text-slate-600 transition hover:text-slate-200"
          >
            <X className="h-3.5 w-3.5" />
          </button>
        </div>
      </div>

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
                    void openConversation(item.id);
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

      <PlanStrip
        todos={plan.todos}
        open={planOpen}
        onToggle={() => setPlanOpen((value) => !value)}
      />
      <ChangesStrip
        changes={workspaceChanges}
        branch={git.data?.branch}
        onOpen={(change) =>
          navigate(
            `/w/${workspaceId}/code?path=${encodeURIComponent(change.path)}&diff=1`,
          )
        }
      />

      <div ref={scrollerRef} className="min-h-0 flex-1 overflow-y-auto px-3 py-3">
        {messages.length === 0 ? (
          <div className="flex h-full flex-col justify-center gap-3">
            <div className="flex items-center gap-2">
              <div className="flex h-7 w-7 items-center justify-center rounded-lg border border-accent/20 bg-accent/10">
                <Sparkles className="h-3.5 w-3.5 text-accent" />
              </div>
              <div className="min-w-0">
                <div className="truncate text-ui text-slate-200">
                  {t("chat.askTitle", { name: workspaceName ?? "codebase" })}
                </div>
                {!hasIndex ? (
                  <div className="flex items-center gap-1 text-micro text-amber">
                    <Database className="h-2.5 w-2.5" />
                    {t("chat.placeholderNoIndex")}
                  </div>
                ) : null}
              </div>
            </div>
            <div className="space-y-1.5">
              {SUGGESTION_KEYS.map((key) => {
                const suggestion = t(key);
                return (
                  <button
                    key={key}
                    type="button"
                    onClick={() => void send(suggestion)}
                    disabled={!hasIndex || pending}
                    className="group flex w-full items-center gap-2 rounded-lg border border-line bg-white/[0.02] px-2.5 py-2 text-left text-meta leading-snug text-slate-400 transition hover:border-accent/25 hover:text-slate-200 disabled:opacity-40"
                  >
                    <span className="min-w-0 flex-1">{suggestion}</span>
                    <ArrowUpRight className="h-3 w-3 shrink-0 text-slate-700 transition group-hover:text-accent" />
                  </button>
                );
              })}
            </div>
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
              />
            ))}
          </div>
        )}
      </div>

      {interaction ? (
        <div className="absolute inset-0 z-30 flex items-center justify-center bg-black/50 p-4">
          <div className="w-full max-w-[320px] rounded-xl border border-line bg-ink-900 p-3 shadow-2xl">
            <div className="mono-label">
              {t(interaction.kind === "approval" ? "chat.approvalTitle" : "chat.questionTitle")}
            </div>
            {interaction.kind === "approval" ? (
              <>
                <p className="mt-2 text-meta leading-relaxed text-slate-300">
                  {t("chat.approvalBody", { tool: interaction.data.tool })}
                </p>
                {interaction.data.args ? (
                  <pre className="mt-2 max-h-24 overflow-auto rounded-md border border-line bg-ink-950/70 p-2 font-mono text-tiny text-slate-400">
                    {interaction.data.args}
                  </pre>
                ) : null}
                <div className="mt-3 flex justify-end gap-2">
                  <Button
                    size="sm"
                    variant="secondary"
                    onClick={() => void resolveInteraction({ approved: false })}
                  >
                    {t("chat.deny")}
                  </Button>
                  <Button
                    size="sm"
                    variant="primary"
                    onClick={() => void resolveInteraction({ approved: true })}
                  >
                    {t("chat.allow")}
                  </Button>
                </div>
              </>
            ) : (
              <>
                <p className="mt-2 text-meta leading-relaxed text-slate-300">
                  {interaction.data.question}
                </p>
                <div className="mt-2 space-y-1">
                  {interaction.data.options?.map((option) => (
                    <button
                      key={option}
                      type="button"
                      onClick={() => void resolveInteraction({ answer: option })}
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
                          void resolveInteraction({ answer: answer.trim() });
                        }
                      }}
                      placeholder={t("chat.answerPlaceholder")}
                      className="h-8 text-meta"
                    />
                    <Button
                      size="sm"
                      variant="primary"
                      disabled={!answer.trim()}
                      onClick={() => void resolveInteraction({ answer: answer.trim() })}
                    >
                      {t("chat.submit")}
                    </Button>
                  </div>
                ) : null}
              </>
            )}
          </div>
        </div>
      ) : null}

      <div className="shrink-0 border-t border-line p-2">
        <div className="relative rounded-lg border border-line bg-ink-950/60 p-1.5 transition focus-within:border-accent/35">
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
              if (event.key === "Enter" && !event.shiftKey) {
                event.preventDefault();
                setMenu(null);
                void send();
              }
            }}
            rows={2}
            placeholder={hasIndex ? t("chat.placeholder") : t("chat.placeholderNoIndex")}
            disabled={!hasIndex || pending}
            className="min-h-[44px] resize-none border-0 bg-transparent px-1 py-1 text-ui focus:ring-0"
          />
          <div className="flex items-center gap-1 px-1">
            <span className="hidden min-w-0 items-center gap-1 font-mono text-tiny text-slate-600 sm:flex">
              <Sparkles className="h-2.5 w-2.5 shrink-0 text-accent/70" />
              <span className="max-w-[140px] truncate">
                {aiConfig.data?.llm?.model || "—"}
              </span>
              {conversationId ? (
                <span className="shrink-0 text-slate-700">{usedPct.toFixed(1)}%</span>
              ) : null}
            </span>
            {pending ? (
              <Button
                size="sm"
                variant="secondary"
                className="ml-auto h-6 px-2 text-micro"
                onClick={stop}
              >
                {t("chat.stop")}
              </Button>
            ) : (
              <Button
                size="sm"
                variant="primary"
                className="ml-auto h-6 px-2 text-micro"
                onClick={() => void send()}
                disabled={!hasIndex || !input.trim()}
              >
                {t("chat.send")}
              </Button>
            )}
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

function MessageRow({
  message,
  onCitation,
  onRegenerate,
  onEdit,
  hideTodos,
}: {
  message: UiMessage;
  onCitation: (citation: Citation) => void;
  onRegenerate?: () => void;
  onEdit?: () => void;
  hideTodos?: boolean;
}) {
  const { t } = useI18n();

  if (message.role === "user") {
    return (
      <div className="group flex justify-end gap-2">
        <div className="max-w-[88%] whitespace-pre-wrap rounded-xl rounded-br-sm border border-accent/20 bg-accent/[0.08] px-2.5 py-1.5 text-ui leading-relaxed text-slate-100">
          {message.content}
        </div>
        {onEdit ? (
          <button
            type="button"
            onClick={onEdit}
            title={t("chat.editMessage")}
            aria-label={t("chat.editMessage")}
            className="mt-0.5 h-6 w-6 shrink-0 rounded-md text-slate-600 opacity-0 transition hover:text-slate-200 group-hover:opacity-100"
          >
            <Pencil className="mx-auto h-3 w-3" />
          </button>
        ) : null}
        <div className="mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-md border border-line bg-white/[0.04]">
          <User className="h-3 w-3 text-slate-400" />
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
          <div className="mb-2 flex flex-wrap gap-1">
            {message.steps.map((step) => (
              <span
                key={step.id}
                className={cn(
                  "inline-flex items-center gap-1 rounded border px-1.5 py-0.5 font-mono text-tiny",
                  step.status === "running"
                    ? "border-accent/30 text-accent"
                    : step.status === "error"
                      ? "border-rose/30 text-rose"
                      : "border-line text-slate-500",
                )}
                title={step.args || step.summary || step.tool}
              >
                {step.status === "running" ? (
                  <Loader2 className="h-2.5 w-2.5 animate-spin" />
                ) : (
                  <CheckCircle2 className="h-2.5 w-2.5" />
                )}
                {step.tool}
                {step.summary ? ` · ${step.summary}` : ""}
              </span>
            ))}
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
        (message.steps?.length || message.citations?.length || message.elapsedMs) ? (
          <div className="mt-2 flex flex-wrap items-center gap-3 font-mono text-tiny text-slate-600">
            {message.steps?.length ? (
              <span className="flex items-center gap-1">
                <Wrench className="h-2.5 w-2.5" />
                {t("chat.turnSteps", { count: message.steps.length })}
                <span className="text-slate-700">
                  ·{" "}
                  {t("chat.turnTools", {
                    count: new Set(message.steps.map((step) => step.tool)).size,
                  })}
                </span>
              </span>
            ) : null}
            {message.citations?.length ? (
              <span className="flex items-center gap-1">
                <FileCode2 className="h-2.5 w-2.5" />
                {t("chat.turnRefs", { count: message.citations.length })}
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
