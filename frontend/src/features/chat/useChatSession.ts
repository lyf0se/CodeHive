import { useEffect, useMemo, useRef, useState } from "react";
import { usePlanModeStore } from "@/store/planMode";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";

import { useI18n } from "@/i18n";
import {
  api,
  type ChatApproval,
  type ChatQuestion,
  type ChatStep,
  type ChatStreamAutoRetryEnd,
  type ChatStreamAutoRetryStart,
  type ChatStreamCompaction,
  type ChatStreamHandlers,
  type ChatTodoItem,
  type ConversationStatus,
} from "@/lib/api";
import type { AIConfig, ChangedFile, ChatMessage, Citation } from "@/lib/types";
import { useApprovalMode } from "@/store/approvalMode";
import { useChatInteractions } from "@/store/chatInteractions";
import { useIsolationModeStore } from "@/store/isolationMode";
import { useUiPrefs } from "@/store/uiPrefs";
import {
  queueKey,
  readQueues,
  writeQueues,
  type QueuedMessage,
  type QueueMap,
} from "./chatQueue";

export type ChatInteraction =
  | { kind: "approval"; data: ChatApproval }
  | { kind: "question"; data: ChatQuestion };

/** CR-18：消息分页页大小（首屏与"加载更早"共用）。 */
const MESSAGE_PAGE_SIZE = 50;
import {
  consumePendingConversation,
  OPEN_CONVERSATION_EVENT,
  type PendingConversation,
} from "./conversationBridge";

/** 自动重试的 UI 状态：start 表示退避等待中，end 表示该次重试的最终结果。 */
export type AutoRetryUiState =
  | ({ kind: "start" } & ChatStreamAutoRetryStart)
  | ({ kind: "end" } & ChatStreamAutoRetryEnd);

export interface UiMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  citations?: Citation[];
  unverified?: string[];
  injection?: string[];
  skill?: string;
  steps?: ChatStep[];
  elapsedMs?: number;
  todos?: ChatTodoItem[];
  changedFiles?: ChangedFile[];
  /** 本轮增量文件检查点 ID，用于一键撤回本轮全部改动。 */
  turnCheckpointId?: string;
  agentRunId?: string;
  runStatus?: string;
  /** 推理模型的思考过程（流式累积；持久化版本在 steps 里的 thinking 步骤）。 */
  reasoning?: string;
  failed?: boolean;
  streaming?: boolean;
}

function toUiMessage(item: ChatMessage): UiMessage {
  return {
    id: item.id,
    role: item.role === "user" ? "user" : "assistant",
    content: item.content,
    citations: item.citations,
    steps: item.steps,
    todos: item.todos,
    changedFiles: item.changed_files ?? [],
    turnCheckpointId:
      (item as ChatMessage & { turn_checkpoint_id?: string }).turn_checkpoint_id ??
      undefined,
    agentRunId: item.agent_run_id ?? undefined,
    runStatus: item.run_status ?? undefined,
  };
}

/** 将会话状态接口返回的挂起交互摘要还原为前端交互卡片状态。 */
function toPendingChatInteraction(
  item: ConversationStatus["pending_interactions"][number],
): ChatInteraction | null {
  if (!item || !item.id) return null;
  const payload = item.payload ?? {};
  if (item.kind === "approval") {
    return {
      kind: "approval",
      data: {
        id: item.id,
        tool: typeof payload.tool === "string" ? payload.tool : "tool",
        args: typeof payload.args === "string" ? payload.args : undefined,
        server: typeof payload.server === "string" ? payload.server : undefined,
        can_allow_session:
          typeof payload.can_allow_session === "boolean"
            ? payload.can_allow_session
            : undefined,
        risk_level:
          typeof payload.risk_level === "string" ? payload.risk_level : undefined,
      },
    };
  }
  if (item.kind === "question") {
    return {
      kind: "question",
      data: {
        id: item.id,
        question: typeof payload.question === "string" ? payload.question : "",
        options: Array.isArray(payload.options)
          ? payload.options.map((opt) => String(opt))
          : [],
        allow_free_text:
          typeof payload.allow_free_text === "boolean"
            ? payload.allow_free_text
            : undefined,
      },
    };
  }
  return null;
}

/**
 * Conversation state shared by the AI side panel. Kept out of the component so
 * the panel can be unmounted/re-mounted without losing the thread identity.
 */
export function useChatSession(workspaceId?: string, activePath?: string) {
  const { t } = useI18n();
  const queryClient = useQueryClient();
  const [messages, setMessages] = useState<UiMessage[]>([]);
  const [input, setInput] = useState("");
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [conversationQuery, setConversationQuery] = useState("");
  const [conversationLimit, setConversationLimit] = useState(50);
  const [pending, setPending] = useState(false);
  // CR-18：消息游标分页——首屏只拉一页，"加载更早"按 before 游标回补。
  const [hasEarlier, setHasEarlier] = useState(false);
  const [loadingEarlier, setLoadingEarlier] = useState(false);
  const [interaction, setInteraction] = useState<ChatInteraction | null>(null);
  /** 当前回合的上下文压缩提示；流结束后清空，不阻塞输入。 */
  const [compaction, setCompaction] = useState<ChatStreamCompaction | null>(null);
  /** 当前回合的自动重试提示；流结束后清空，不阻塞输入。 */
  const [autoRetry, setAutoRetry] = useState<AutoRetryUiState | null>(null);
  const planMode = usePlanModeStore((state) => state.enabled);
  const setPlanMode = usePlanModeStore((state) => state.setEnabled);
  const [queuedByKey, setQueuedByKey] = useState<QueueMap>(() => readQueues());
  const currentQueueKey = queueKey(workspaceId, conversationId);
  const queued = useMemo(
    () =>
      (queuedByKey[currentQueueKey] ?? []).filter(
        (item) => item.workspaceId === workspaceId,
      ),
    [queuedByKey, currentQueueKey, workspaceId],
  );
  const abortRef = useRef<AbortController | null>(null);
  const lastEventIdRef = useRef<string | null>(null);
  const resolvedInteractionIdsRef = useRef<Set<string>>(new Set());
  // 新会话第一轮结束时，把 __new__ 队列迁到真实会话 id，避免排队消息丢失。
  const migrateQueueRef = useRef(false);

  useEffect(() => {
    writeQueues(queuedByKey);
  }, [queuedByKey]);

  useEffect(() => {
    if (!conversationId || !workspaceId || !migrateQueueRef.current) return;
    migrateQueueRef.current = false;
    const fromKey = queueKey(workspaceId, null);
    const toKey = queueKey(workspaceId, conversationId);
    setQueuedByKey((prev) => {
      const incoming = prev[fromKey] ?? [];
      if (!incoming.length) return prev;
      const next = {
        ...prev,
        [toKey]: [...incoming, ...(prev[toKey] ?? [])],
      };
      delete next[fromKey];
      return next;
    });
  }, [conversationId, workspaceId]);

  const updateCurrentQueue = (
    updater: (items: QueuedMessage[]) => QueuedMessage[],
  ) => {
    setQueuedByKey((prev) => ({
      ...prev,
      [currentQueueKey]: updater(prev[currentQueueKey] ?? []),
    }));
  };

  const conversations = useQuery({
    queryKey: ["conversations", workspaceId, conversationQuery, conversationLimit],
    queryFn: () =>
      api.conversations(
        workspaceId!,
        false,
        conversationQuery,
        conversationLimit,
      ),
    enabled: Boolean(workspaceId),
  });

  const abort = () => {
    if (workspaceId && conversationId) {
      void api.abortConversation(workspaceId, conversationId).catch(() => {});
    }
    abortRef.current?.abort();
    abortRef.current = null;
  };

  const stopAll = () => {
    updateCurrentQueue(() => []);
    abort();
  };

  useEffect(() => {
    setMessages([]);
    setConversationId(null);
    setInput("");
    setPending(false);
    setHasEarlier(false);
    setInteraction(null);
    setCompaction(null);
    setAutoRetry(null);
    setConversationQuery("");
    setConversationLimit(50);
    lastEventIdRef.current = null;
    resolvedInteractionIdsRef.current.clear();
    migrateQueueRef.current = false;
    abortRef.current?.abort();
  }, [workspaceId]);

  useEffect(() => () => abortRef.current?.abort(), []);

  /** 构建聊天、断线重连与 Plan 执行共用的 SSE 事件处理器，并统一托管流式状态收尾。 */
  const executeAssistantStream = async (
    assistantId: string,
    startedAt: number,
    invokeStream: (handlers: ChatStreamHandlers) => Promise<void>,
  ) => {
    setPending(true);
    setCompaction(null);
    setAutoRetry(null);
    const controller = new AbortController();
    abortRef.current = controller;
    let finished = false;

    // 只有仍属于当前流、未被中止且未结束的事件才能写入共享 UI 状态，
    // 避免旧流在新建会话 / 切换 workspace 后仍把压缩提示写回来。
    const isLiveStream = () =>
      !finished && !controller.signal.aborted && abortRef.current === controller;

    const patch = (changes: Partial<UiMessage>) =>
      setMessages((prev) =>
        prev.map((item) => (item.id === assistantId ? { ...item, ...changes } : item)),
      );

    // 流提前结束或被中止时：保留已到达内容或步骤，丢弃纯空占位气泡。
    const settle = () =>
      setMessages((prev) =>
        prev.flatMap((item) => {
          if (item.id !== assistantId) return [item];
          const hasContentOrSteps = Boolean(
            item.content ||
              (item.steps && item.steps.length > 0) ||
              item.reasoning,
          );
          if (!hasContentOrSteps) return [];
          return [
            {
              ...item,
              streaming: false,
              failed: true,
              steps: (item.steps ?? []).map((s) =>
                s.status === "running" ? { ...s, status: "error" as const } : s,
              ),
            },
          ];
        }),
      );

    // 失败尝试的流式正文与未完成片段：服务端已丢弃，前端同步清空，
    // 让重试后的 delta / part 从干净状态继续（retry 与 auto_retry_start 共用）。
    const discardFailedAttempt = () =>
      setMessages((prev) =>
        prev.map((item) => {
          if (item.id !== assistantId) return item;
          return {
            ...item,
            content: "",
            reasoning: "",
            // 只丢弃失败尝试遗留的未完成流式片段；已完成的工具/思考/过渡步骤
            // 在服务端已落库，保留它们与重试后的片段衔接。
            steps: (item.steps ?? []).filter(
              (step) =>
                step.status !== "running" ||
                (step.kind !== "reasoning" && step.kind !== "text"),
            ),
          };
        }),
      );

    const handlers: ChatStreamHandlers = {
      signal: controller.signal,
      lastEventId: lastEventIdRef.current ?? undefined,
      onEventId: (id) => {
        lastEventIdRef.current = id;
      },
      onMeta: (meta) => {
        setConversationId(meta.conversation_id);
        if (meta.injection_warnings?.length) {
          patch({ injection: meta.injection_warnings });
        }
        if (meta.skill) {
          patch({ skill: meta.skill });
        }
      },
      onApproval: (approval) => {
        if (resolvedInteractionIdsRef.current.has(approval.id)) return;
        setInteraction({ kind: "approval", data: approval });
      },
      onQuestion: (question) => {
        if (resolvedInteractionIdsRef.current.has(question.id)) return;
        setInteraction({ kind: "question", data: question });
      },
      onStep: (step) => {
        setMessages((prev) =>
          prev.map((item) => {
            if (item.id !== assistantId) return item;
            const currentSteps = item.steps ?? [];
            // 若是思考结束结算 step，直接就地补全末尾活跃思考卡片的耗时与最终文本
            if (step.kind === "reasoning" || step.tool === "thinking") {
              const runningThinkIdx = currentSteps.findIndex(
                (s) => s.status === "running" && (s.kind === "reasoning" || s.tool === "thinking"),
              );
              if (runningThinkIdx !== -1) {
                const updated = [...currentSteps];
                updated[runningThinkIdx] = { ...updated[runningThinkIdx], ...step };
                return { ...item, steps: updated };
              }
            }
            const nextSteps = currentSteps.map((s) =>
              s.status === "running" && (s.kind === "reasoning" || s.tool === "thinking")
                ? { ...s, status: "done" as const }
                : s,
            );
            const existsIdx = nextSteps.findIndex((existing) => existing.id === step.id);
            if (existsIdx !== -1) {
              nextSteps[existsIdx] = { ...nextSteps[existsIdx], ...step };
              return { ...item, steps: nextSteps };
            }
            return { ...item, steps: [...nextSteps, step] };
          }),
        );
        if (
          step.status === "done" &&
          ["write_file", "edit_file", "apply_patch", "patch", "bash", "run_command", "pwsh"].includes(
            step.tool,
          )
        ) {
          queryClient.invalidateQueries({ queryKey: ["tree", workspaceId] });
          queryClient.invalidateQueries({ queryKey: ["file", workspaceId] });
          queryClient.invalidateQueries({ queryKey: ["symbols", workspaceId] });
          queryClient.invalidateQueries({ queryKey: ["files", workspaceId] });
          queryClient.invalidateQueries({ queryKey: ["git", workspaceId] });
        }
      },
      onTodo: (items) => patch({ todos: items }),
      onDelta: (piece) =>
        setMessages((prev) =>
          prev.map((item) =>
            item.id === assistantId ? { ...item, content: item.content + piece } : item,
          ),
        ),
      onPart: (part) =>
        setMessages((prev) =>
          prev.map((item) => {
            if (item.id !== assistantId) return item;
            const steps = [...(item.steps ?? [])];
            if (part.kind === "promote_text") {
              for (let i = 0; i < steps.length; i += 1) {
                const s = steps[i];
                if (s.status === "running" && (s.kind === "reasoning" || s.tool === "thinking")) {
                  steps[i] = { ...s, status: "done" };
                }
              }
              if (part.text.trim()) {
                steps.push({
                  id: part.id ?? `note-${steps.length}`,
                  tool: "text",
                  kind: "text",
                  text: part.text,
                  status: "done",
                });
              }
              return { ...item, content: "", steps };
            }
            const last = steps[steps.length - 1];
            if (last && last.kind === part.kind && last.status === "running") {
              steps[steps.length - 1] = {
                ...last,
                text: (last.text ?? "") + part.text,
                status: "running",
              };
            } else {
              if (last && last.status === "running") {
                steps[steps.length - 1] = { ...last, status: "done" };
              }
              steps.push({
                id: `part-${steps.length}`,
                tool: part.kind === "reasoning" ? "thinking" : part.kind,
                kind: part.kind,
                text: part.text,
                status: "running",
              });
            }
            return { ...item, steps };
          }),
        ),
      onCompaction: (payload) => {
        if (!isLiveStream()) return;
        setCompaction(payload);
      },
      onRetry: () => {
        if (!isLiveStream()) return;
        discardFailedAttempt();
      },
      onAutoRetryStart: (payload) => {
        if (!isLiveStream()) return;
        // mid-stream 断流与上下文 retry 语义一致：后端已清空失败尝试累计，
        // 前端同步丢弃半截正文，避免与重试回答拼接。
        discardFailedAttempt();
        setAutoRetry({ kind: "start", ...payload });
      },
      onAutoRetryEnd: (payload) => {
        if (!isLiveStream()) return;
        setAutoRetry({ kind: "end", ...payload });
      },
      onReasoning: (piece) =>
        setMessages((prev) =>
          prev.map((item) =>
            item.id === assistantId
              ? { ...item, reasoning: (item.reasoning ?? "") + piece }
              : item,
          ),
        ),
      onDone: (done) => {
        finished = true;
        lastEventIdRef.current = null;
        setConversationId(done.conversation_id);
        setInteraction(null);
        setMessages((prev) =>
          prev.map((item) =>
            item.id === assistantId
              ? {
                  ...item,
                  id: done.message_id,
                  content: done.content ?? item.content,
                  elapsedMs: Math.round(performance.now() - startedAt),
                  citations: done.citations,
                  unverified: done.unverified_refs ?? [],
                  changedFiles: done.changed_files ?? [],
                  turnCheckpointId: done.turn_checkpoint_id,
                  streaming: false,
                  steps: (item.steps ?? []).map((s) =>
                    s.status === "running" ? { ...s, status: "done" as const } : s,
                  ),
                }
              : item,
          ),
        );
        queryClient.invalidateQueries({ queryKey: ["conversations", workspaceId] });
        queryClient.invalidateQueries({
          queryKey: ["context", workspaceId, done.conversation_id],
        });
        queryClient.invalidateQueries({ queryKey: ["tree", workspaceId] });
        queryClient.invalidateQueries({ queryKey: ["file", workspaceId] });
        queryClient.invalidateQueries({ queryKey: ["symbols", workspaceId] });
        queryClient.invalidateQueries({ queryKey: ["files", workspaceId] });
        queryClient.invalidateQueries({ queryKey: ["git", workspaceId] });
      },
    };

    try {
      await invokeStream(handlers);

      if (!finished) {
        // The stream closed without a done event.
        settle();
      }
    } catch (error) {
      if (controller.signal.aborted) {
        setInteraction(null);
        settle();
        return;
      }
      const message = error instanceof Error ? error.message : t("chat.requestFailed");
      toast.error(t("chat.failedTitle"), { description: message });
      setInteraction(null);
      setMessages((prev) =>
        prev.map((item) =>
          item.id === assistantId
            ? {
                ...item,
                streaming: false,
                failed: true,
                content: item.content || t("chat.failedMessage", { message }),
                steps: (item.steps ?? []).map((s) =>
                  s.status === "running" ? { ...s, status: "error" as const } : s,
                ),
              }
            : item,
        ),
      );
    } finally {
      setPending(false);
      setCompaction(null);
      setAutoRetry(null);
      if (abortRef.current === controller) abortRef.current = null;
    }
  };

  /** 断线/刷新后接续运行中会话的 SSE 流：创建或复用尾部流式占位助手消息。 */
  const reconnectRunningConversation = async (
    targetId: string,
    initialMessages: UiMessage[],
  ) => {
    if (!workspaceId) return;
    const last = initialMessages[initialMessages.length - 1];
    const reusePlaceholder = Boolean(
      last && last.role === "assistant" && (last.streaming || !last.content.trim()),
    );
    const assistantId = reusePlaceholder ? last!.id : crypto.randomUUID();
    if (!reusePlaceholder) {
      setMessages((prev) => [
        ...prev,
        { id: assistantId, role: "assistant", content: "", streaming: true },
      ]);
    } else if (!last!.streaming) {
      setMessages((prev) =>
        prev.map((item) =>
          item.id === assistantId ? { ...item, streaming: true } : item,
        ),
      );
    }
    const startedAt = performance.now();
    await executeAssistantStream(assistantId, startedAt, (handlers) =>
      api.reconnectConversationStream(workspaceId, targetId, {
        ...handlers,
        // 从当前后台任务序号 0 重放未落地事件，确保刷新后也能补全过程步骤与增量文本。
        afterSeq: 0,
      }),
    );
  };

  const startNewSession = () => {
    migrateQueueRef.current = false;
    abort();
    lastEventIdRef.current = null;
    resolvedInteractionIdsRef.current.clear();
    setMessages([]);
    setConversationId(null);
    setInput("");
    setPending(false);
    setHasEarlier(false);
    setInteraction(null);
    setCompaction(null);
    setAutoRetry(null);
  };

  const openConversation = async (id: string) => {
    if (!workspaceId) return;
    // 显式打开会话意味着上一轮的状态提示已过时；即使当前流仍在跑、
    // 切换被 pending 拒绝，也不让旧提示残留到新的导航意图之后。
    setCompaction(null);
    setAutoRetry(null);
    if (pending) return;
    migrateQueueRef.current = false;
    abort();
    lastEventIdRef.current = null;
    setInteraction(null);
    try {
      const history = await api.messages(workspaceId, id, {
        limit: MESSAGE_PAGE_SIZE,
      });
      const uiMessages = history.map(toUiMessage);
      setConversationId(id);
      setMessages(uiMessages);
      setHasEarlier(history.length >= MESSAGE_PAGE_SIZE);

      // 查询会话后台执行态，自动恢复挂起交互卡片并重连活跃流。
      if (typeof api.conversationStatus === "function") {
        let status: ConversationStatus | null = null;
        try {
          status = await api.conversationStatus(workspaceId, id);
        } catch {
          status = null;
        }
        if (status?.pending_interactions?.length) {
          const restored = toPendingChatInteraction(status.pending_interactions[0]);
          if (restored) setInteraction(restored);
        }
        if (
          status?.running &&
          typeof api.reconnectConversationStream === "function"
        ) {
          await reconnectRunningConversation(id, uiMessages);
        }
      }
    } catch (error) {
      toast.error(t("chat.historyFailed"), {
        description: error instanceof Error ? error.message : undefined,
      });
    }
  };

  /** CR-18：以当前最早一条为游标向前回补一页，插到列表头部。 */
  const loadEarlier = async () => {
    if (!workspaceId || !conversationId || pending || loadingEarlier) return;
    const oldest = messages[0];
    if (!oldest) return;
    setLoadingEarlier(true);
    try {
      const older = await api.messages(workspaceId, conversationId, {
        limit: MESSAGE_PAGE_SIZE,
        before: oldest.id,
      });
      setMessages((prev) => {
        const known = new Set(prev.map((item) => item.id));
        const prepend = older
          .map(toUiMessage)
          .filter((item) => !known.has(item.id));
        return [...prepend, ...prev];
      });
      setHasEarlier(older.length >= MESSAGE_PAGE_SIZE);
    } catch (error) {
      toast.error(t("chat.historyFailed"), {
        description: error instanceof Error ? error.message : undefined,
      });
    } finally {
      setLoadingEarlier(false);
    }
  };

  useEffect(() => {
    if (!workspaceId || pending) return;
    const pendingId = consumePendingConversation(workspaceId);
    if (pendingId) void openConversation(pendingId);
    const handler = (event: Event) => {
      const detail = (event as CustomEvent<PendingConversation>).detail;
      if (
        detail?.workspaceId === workspaceId &&
        detail.conversationId &&
        !pending
      ) {
        void openConversation(detail.conversationId);
      }
    };
    window.addEventListener(OPEN_CONVERSATION_EVENT, handler);
    return () => window.removeEventListener(OPEN_CONVERSATION_EVENT, handler);
    // openConversation is intentionally read from the latest render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [workspaceId, pending]);

  // 会话里挂着正在执行的 AgentRun 时，定期刷新消息，让状态与 patch 文件跟上。
  const hasActiveRun = messages.some(
    (item) =>
      Boolean(item.agentRunId) &&
      ["pending", "running", "waiting_approval"].includes(item.runStatus ?? ""),
  );

  useEffect(() => {
    if (!workspaceId || !conversationId || pending || !hasActiveRun) return;
    let cancelled = false;
    const timer = window.setInterval(() => {
      void (async () => {
        try {
          // CR-18：轮询固定取最大窗口（200）——比首屏页大，覆盖已加载的历史，
          // 未匹配到的本地消息在下方按"更早"与"未落库"分别保留。
          const history = await api.messages(workspaceId, conversationId, {
            limit: 200,
          });
          if (cancelled) return;
          setMessages((prev) => {
            const local = new Map(prev.map((item) => [item.id, item]));
            const mapped = history.map((item) => {
              const next = toUiMessage(item);
              const existing = local.get(next.id);
              return existing ? { ...next, elapsedMs: existing.elapsedMs } : next;
            });
            const known = new Set(mapped.map((item) => item.id));
            // 比本次窗口更早的历史（用户翻过页）保留在头部。
            const earlier = prev.filter(
              (item) =>
                !known.has(item.id) && !item.streaming && !item.failed,
            );
            const unsaved = prev.filter(
              (item) => !known.has(item.id) && (item.failed || item.streaming),
            );
            return [...earlier, ...mapped, ...unsaved];
          });
        } catch {
          /* 轮询失败不打断当前会话 */
        }
      })();
    }, 4000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [workspaceId, conversationId, pending, hasActiveRun]);

  const runStream = async (
    text: string,
    options: { regenerate?: boolean; editMessageId?: string } = {},
  ) => {
    if (!text || pending || !workspaceId) return;
    if (conversationId === null) migrateQueueRef.current = true;
    // 新一轮对话流序号从 1 重新开始，必须清空上一轮残留的 lastEventId。
    lastEventIdRef.current = null;

    const startedAt = performance.now();
    const assistantId = crypto.randomUUID();
    setMessages((prev) => {
      const placeholder: UiMessage = {
        id: assistantId,
        role: "assistant",
        content: "",
        streaming: true,
      };
      if (options.regenerate) {
        const next = [...prev];
        while (next.length && next[next.length - 1].role === "assistant") next.pop();
        return [...next, placeholder];
      }
      if (options.editMessageId) {
        const index = prev.findIndex((item) => item.id === options.editMessageId);
        const kept = index >= 0 ? prev.slice(0, index + 1) : [...prev];
        if (index >= 0) kept[index] = { ...kept[index], content: text };
        return [...kept, placeholder];
      }
      return [
        ...prev,
        { id: crypto.randomUUID(), role: "user", content: text },
        placeholder,
      ];
    });
    setInput("");

    const cachedThinking = queryClient.getQueryData<AIConfig>(["ai-config"])?.llm
      ?.thinking_level;
    await executeAssistantStream(assistantId, startedAt, (handlers) =>
      api.chatStream(
        workspaceId,
        {
          message: text,
          conversation_id: conversationId ?? undefined,
          path: activePath,
          regenerate: options.regenerate,
          edit_message_id: options.editMessageId,
          plan_mode:
            usePlanModeStore.getState().enabled ||
            /^\/(?:plan|计划)(?:\s+|$)/i.test(text),
          approval_mode: useApprovalMode.getState().mode,
          require_isolation: useIsolationModeStore.getState().enabled,
          terminal_shell: useUiPrefs.getState().terminalShell,
          ...(cachedThinking ? { thinking_level: cachedThinking } : {}),
        },
        handlers,
      ),
    );
  };

  // 回答生成中继续输入：先入队，当前流结束后自动发送下一条。
  useEffect(() => {
    if (pending || !workspaceId || !queued.length) return;
    const next = queued[0];
    updateCurrentQueue((items) => items.filter((item) => item.id !== next.id));
    void runStream(next.text);
    // runStream 读取当前渲染的最新状态，队列由 pending/queued 驱动。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pending, queued, workspaceId, currentQueueKey]);

  const send = async (override?: string) => {
    const text = (override ?? input).trim();
    if (!text) return;
    if (pending) {
      if (!workspaceId) return;
      updateCurrentQueue((items) => [
        ...items,
        {
          id: crypto.randomUUID(),
          text,
          workspaceId,
          conversationId: conversationId ?? undefined,
        },
      ]);
      setInput("");
      return;
    }
    await runStream(text);
  };

  const removeQueued = (id: string) => {
    updateCurrentQueue((items) => items.filter((item) => item.id !== id));
  };

  const interject = async (override?: string) => {
    const text = (override ?? input).trim();
    if (!text) return;
    if (!pending || !conversationId || !workspaceId) {
      await send(text);
      return;
    }
    try {
      const result = await api.interject(workspaceId, conversationId, text);
      setMessages((prev) => {
        const record: UiMessage = {
          id: result.message_id,
          role: "user",
          content: text,
        };
        const streamingIndex = prev.findIndex((item) => item.streaming);
        if (streamingIndex === -1) return [...prev, record];
        return [
          ...prev.slice(0, streamingIndex),
          record,
          ...prev.slice(streamingIndex),
        ];
      });
      setInput("");
    } catch (error) {
      updateCurrentQueue((items) => [
        ...items,
        {
          id: crypto.randomUUID(),
          text,
          workspaceId,
          conversationId: conversationId ?? undefined,
        },
      ]);
      setInput("");
      toast.info(t("chat.interjectQueued"), {
        description: error instanceof Error ? error.message : undefined,
      });
    }
  };

  const regenerate = async () => {
    const lastUser = [...messages].reverse().find((item) => item.role === "user");
    if (lastUser) await runStream(lastUser.content, { regenerate: true });
  };

  const editMessage = async (id: string, text: string) => {
    const value = text.trim();
    if (value) await runStream(value, { editMessageId: id });
  };

  const resolveInteraction = async (body: {
    approved?: boolean;
    answer?: string;
    scope?: "once" | "session";
  }) => {
    if (!workspaceId || !interaction) return;
    const id = interaction.data.id;
    resolvedInteractionIdsRef.current.add(id);
    if (conversationId) {
      const record =
        interaction.kind === "approval"
          ? {
              id,
              workspaceId,
              conversationId,
              kind: "approval" as const,
              tool: interaction.data.tool,
              args: interaction.data.args,
              approved: body.approved,
            }
          : {
              id,
              workspaceId,
              conversationId,
              kind: "question" as const,
              question: interaction.data.question,
              options: interaction.data.options,
              answer: body.answer,
            };
      useChatInteractions.getState().add(record);
    }
    setInteraction(null);
    try {
      await api.resolveInteraction(workspaceId, id, body);
    } catch {
      /* 交互可能已超时，前端不再重试 */
    }
  };

  /** 批准当前计划：自动关闭 Plan 模式，并在当前会话流式推进执行（无会话时回退普通执行）。 */
  const approvePlan = async (planText?: string, feedback?: string) => {
    if (pending || !workspaceId) return;
    if (usePlanModeStore.getState().enabled) {
      usePlanModeStore.getState().setEnabled(false);
    }
    const fallbackPlan = [...messages]
      .reverse()
      .find((item) => item.role === "assistant" && item.content.trim().length > 0)?.content;
    const resolvedPlan = (planText ?? fallbackPlan ?? "").trim();
    const cleanFeedback = feedback?.trim() || undefined;
    if (!resolvedPlan && !cleanFeedback) return;

    if (conversationId) {
      lastEventIdRef.current = null;
      const startedAt = performance.now();
      const assistantId = crypto.randomUUID();
      setMessages((prev) => [
        ...prev,
        { id: assistantId, role: "assistant", content: "", streaming: true },
      ]);
      await executeAssistantStream(assistantId, startedAt, (handlers) =>
        api.approvePlanStream(
          workspaceId,
          conversationId,
          {
            plan_text: resolvedPlan || undefined,
            feedback: cleanFeedback,
            approval_mode: useApprovalMode.getState().mode,
          },
          handlers,
        ),
      );
      return;
    }

    const fallbackPrompt = cleanFeedback
      ? resolvedPlan
        ? `${resolvedPlan}\n\n${cleanFeedback}`
        : cleanFeedback
      : resolvedPlan;
    await runStream(fallbackPrompt);
  };

  return {
    messages,
    input,
    setInput,
    pending,
    compaction,
    autoRetry,
    planMode,
    setPlanMode,
    approvePlan,
    // CR-18：消息游标分页（"加载更早"）。
    hasEarlier,
    loadingEarlier,
    loadEarlier,
    queued,
    removeQueued,
    interaction,
    resolveInteraction,
    stop: stopAll,
    conversationId,
    conversations,
    conversationQuery,
    setConversationQuery,
    conversationLimit,
    loadMoreConversations: () => setConversationLimit((value) => value + 50),
    startNewSession,
    openConversation,
    send,
    interject,
    regenerate,
    editMessage,
  };
}
