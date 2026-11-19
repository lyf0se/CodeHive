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
  type ChatTodoItem,
} from "@/lib/api";
import type { ChangedFile, ChatMessage, Citation } from "@/lib/types";
import { useApprovalMode } from "@/store/approvalMode";
import { useChatInteractions } from "@/store/chatInteractions";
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
    agentRunId: item.agent_run_id ?? undefined,
    runStatus: item.run_status ?? undefined,
  };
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
    setConversationQuery("");
    setConversationLimit(50);
    migrateQueueRef.current = false;
    abortRef.current?.abort();
  }, [workspaceId]);

  useEffect(() => () => abortRef.current?.abort(), []);

  const startNewSession = () => {
    migrateQueueRef.current = false;
    abort();
    setMessages([]);
    setConversationId(null);
    setInput("");
    setPending(false);
    setHasEarlier(false);
  };

  const openConversation = async (id: string) => {
    if (!workspaceId || pending) return;
    migrateQueueRef.current = false;
    abort();
    try {
      const history = await api.messages(workspaceId, id, {
        limit: MESSAGE_PAGE_SIZE,
      });
      setConversationId(id);
      setMessages(history.map(toUiMessage));
      setHasEarlier(history.length >= MESSAGE_PAGE_SIZE);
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
    setPending(true);

    const controller = new AbortController();
    abortRef.current = controller;
    let finished = false;

    const patch = (changes: Partial<UiMessage>) =>
      setMessages((prev) =>
        prev.map((item) => (item.id === assistantId ? { ...item, ...changes } : item)),
      );

    // Aborted or truncated: keep whatever arrived, drop an empty placeholder.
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

    try {
      await api.chatStream(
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
        },
        {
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
          onApproval: (approval) => setInteraction({ kind: "approval", data: approval }),
          onQuestion: (question) => setInteraction({ kind: "question", data: question }),
          onStep: (step) =>
            setMessages((prev) =>
              prev.map((item) => {
                if (item.id !== assistantId) return item;
                const steps = (item.steps ?? []).map((s) =>
                  s.status === "running" && (s.kind === "reasoning" || s.tool === "thinking")
                    ? { ...s, status: "done" as const }
                    : s,
                );
                return {
                  ...item,
                  steps: [
                    ...steps.filter((existing) => existing.id !== step.id),
                    step,
                  ],
                };
              }),
            ),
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
                const last = steps[steps.length - 1];
                if (last && last.kind === part.kind) {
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
          },
        },
      );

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
      if (abortRef.current === controller) abortRef.current = null;
    }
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

  const resolveInteraction = async (body: { approved?: boolean; answer?: string }) => {
    if (!workspaceId || !interaction) return;
    const id = interaction.data.id;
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

  return {
    messages,
    input,
    setInput,
    pending,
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
