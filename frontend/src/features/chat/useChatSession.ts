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
  type ChatStreamDone,
  type ChatStreamHandlers,
  type ChatStreamToolUpdate,
  type ChatTodoItem,
  type ConversationStatus,
  type ToolStreamChunk,
} from "@/lib/api";
import type {
  AIConfig,
  ChangedFile,
  ChatAttachment,
  ChatMessage,
  Citation,
  Conversation,
  ExtensionUiSlot,
  ExtensionUiSlotArea,
} from "@/lib/types";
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

function lastConversationStorageKey(workspaceId: string): string {
  return `codehive:last-conversation:${workspaceId}`;
}

function readLastConversation(workspaceId?: string): string | null {
  if (!workspaceId) return null;
  try {
    return window.sessionStorage.getItem(lastConversationStorageKey(workspaceId));
  } catch {
    return null;
  }
}

function writeLastConversation(workspaceId: string, conversationId: string): void {
  try {
    window.sessionStorage.setItem(lastConversationStorageKey(workspaceId), conversationId);
  } catch {
    /* private mode */
  }
}

function clearLastConversation(workspaceId?: string): void {
  if (!workspaceId) return;
  try {
    window.sessionStorage.removeItem(lastConversationStorageKey(workspaceId));
  } catch {
    /* private mode */
  }
}
import {
  consumePendingConversation,
  OPEN_CONVERSATION_EVENT,
  type PendingConversation,
} from "./conversationBridge";

const ALLOWED_IMAGE_MIMES = new Set([
  "image/png",
  "image/jpeg",
  "image/webp",
  "image/gif",
]);
const MAX_IMAGE_BYTES = 10 * 1024 * 1024;
const MAX_IMAGE_COUNT = 6;

const MAX_IMAGE_DIMENSION = 2000;
const AUTO_COMPRESS_THRESHOLD_BYTES = 3_500_000;

function readFileAsDataUrl(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result ?? ""));
    reader.onerror = () => reject(reader.error ?? new Error("read image failed"));
    reader.readAsDataURL(file);
  });
}

/** 对非 GIF 超大或高分辨率图片自动等比缩放并压缩转码，防止超过上游 5MB Base64 硬限制。 */
async function compressImageIfNeeded(
  file: File,
): Promise<{ dataUrl: string; mimeType: string; name: string }> {
  const rawMime = (file.type || "image/png").toLowerCase();
  const origName = file.name || "image.png";
  const rawDataUrl = await readFileAsDataUrl(file);
  if (rawMime === "image/gif" || typeof window === "undefined") {
    return { dataUrl: rawDataUrl, mimeType: rawMime, name: origName };
  }
  const createBitmap = globalThis.createImageBitmap;
  if (typeof createBitmap !== "function" || typeof document === "undefined") {
    return { dataUrl: rawDataUrl, mimeType: rawMime, name: origName };
  }
  try {
    const bitmap = await createBitmap(file);
    try {
      const { width, height } = bitmap;
      const maxEdge = Math.max(width, height);
      const needsResize = maxEdge > MAX_IMAGE_DIMENSION;
      const needsSizeShrink = file.size > AUTO_COMPRESS_THRESHOLD_BYTES;
      if (!needsResize && !needsSizeShrink) {
        return { dataUrl: rawDataUrl, mimeType: rawMime, name: origName };
      }
      const scale = needsResize ? MAX_IMAGE_DIMENSION / maxEdge : 1;
      const targetW = Math.max(1, Math.round(width * scale));
      const targetH = Math.max(1, Math.round(height * scale));
      const canvas = document.createElement("canvas");
      canvas.width = targetW;
      canvas.height = targetH;
      const ctx2d = canvas.getContext("2d");
      if (!ctx2d) {
        return { dataUrl: rawDataUrl, mimeType: rawMime, name: origName };
      }
      ctx2d.drawImage(bitmap, 0, 0, targetW, targetH);
      const compressed = canvas.toDataURL("image/jpeg", 0.85);
      if (
        compressed &&
        compressed.startsWith("data:image/") &&
        compressed.length < rawDataUrl.length
      ) {
        const nextName = origName.replace(/\.[^.]+$/, "") + ".jpg";
        return { dataUrl: compressed, mimeType: "image/jpeg", name: nextName };
      }
    } finally {
      bitmap.close?.();
    }
  } catch {
    // 浏览器不支持或测试环境不可用时回退原始图片 Data URL
  }
  return { dataUrl: rawDataUrl, mimeType: rawMime, name: origName };
}

/** 自动重试的 UI 状态：start 表示退避等待中，end 表示该次重试的最终结果。 */
export type AutoRetryUiState =
  | ({ kind: "start" } & ChatStreamAutoRetryStart)
  | ({ kind: "end" } & ChatStreamAutoRetryEnd);

/** 单次工具调用的实时输出缓冲；工具结束后由 step.output 最终摘要接管展示。 */
export interface ToolStreamState {
  toolName: string;
  /** 按 sequence 去重并升序排列的增量块。 */
  chunks: ToolStreamChunk[];
}

/** 防止异常流导致内存无限增长。 */
const MAX_TOOL_STREAM_CHUNKS = 500;

/** 同一 tool_call_id 内按 sequence 去重并升序插入增量块。 */
function appendToolChunk(
  chunks: ToolStreamChunk[],
  update: ChatStreamToolUpdate,
): ToolStreamChunk[] {
  if (chunks.some((chunk) => chunk.sequence === update.sequence)) return chunks;
  const next = [
    ...chunks,
    {
      sequence: update.sequence,
      text: update.partial_output,
      stream: update.stream,
    },
  ] satisfies ToolStreamChunk[];
  next.sort((a, b) => a.sequence - b.sequence);
  return next.length > MAX_TOOL_STREAM_CHUNKS
    ? next.slice(-MAX_TOOL_STREAM_CHUNKS)
    : next;
}

export interface UiMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  attachments?: ChatAttachment[];
  citations?: Citation[];
  unverified?: string[];
  injection?: string[];
  skill?: string;
  steps?: ChatStep[];
  /** tool_call_id → 实时输出缓冲；step 到达前也可承载轻量展示。 */
  toolStreams?: Record<string, ToolStreamState>;
  elapsedMs?: number;
  todos?: ChatTodoItem[];
  changedFiles?: ChangedFile[];
  /** 本轮增量文件检查点 ID，用于一键撤回本轮全部改动。 */
  turnCheckpointId?: string;
  agentRunId?: string;
  runStatus?: string;
  /** 推理模型的思考过程（流式累积；持久化版本在 steps 里的 thinking 步骤）。 */
  reasoning?: string;
  /** 中途插话消息的吸收状态（pending：待转向；applied：已被代理吸收）。 */
  interjectStatus?: "pending" | "applied";
  createdAt?: string;
  failed?: boolean;
  streaming?: boolean;
}

function toUiMessage(item: ChatMessage): UiMessage {
  const fallbackCheckpointId = ([...(item.steps ?? [])] as ChatStep[])
    .reverse()
    .find((step) => typeof step.checkpoint_id === "string" && step.checkpoint_id)
    ?.checkpoint_id;
  return {
    id: item.id,
    role: item.role === "user" ? "user" : "assistant",
    content: item.content,
    attachments: item.attachments,
    citations: item.citations,
    steps: item.steps,
    todos: item.todos,
    changedFiles: item.changed_files ?? [],
    turnCheckpointId: fallbackCheckpointId ?? undefined,
    agentRunId: item.agent_run_id ?? undefined,
    runStatus: item.run_status ?? undefined,
    createdAt: item.created_at,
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
export interface ChatSessionOptions {
  /**
   * 分支切换请求在途时为 true：阻断新发送与排队消息自动出队，
   * 避免切换尚未落地时把消息写到旧分支上。
   */
  blockSend?: boolean;
}

export function useChatSession(
  workspaceId?: string,
  activePath?: string,
  options: ChatSessionOptions = {},
) {
  const blockSend = options.blockSend ?? false;
  const { t } = useI18n();
  const queryClient = useQueryClient();
  const [messages, setMessages] = useState<UiMessage[]>([]);
  const [input, setInput] = useState("");
  const [attachments, setAttachments] = useState<ChatAttachment[]>([]);
  const [uploadingAttachments, setUploadingAttachments] = useState(false);
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [conversationQuery, setConversationQuery] = useState("");
  const [conversationLimit, setConversationLimit] = useState(50);
  const [pending, setPending] = useState(false);
  const [queuePaused, setQueuePaused] = useState(false);
  // CR-18：消息游标分页——首屏只拉一页，"加载更早"按 before 游标回补。
  const [hasEarlier, setHasEarlier] = useState(false);
  const [loadingEarlier, setLoadingEarlier] = useState(false);
  const [interaction, setInteraction] = useState<ChatInteraction | null>(null);
  /** 当前回合的上下文压缩提示；流结束后清空，不阻塞输入。 */
  const [compaction, setCompaction] = useState<ChatStreamCompaction | null>(null);
  /** 当前回合的自动重试提示；流结束后清空，不阻塞输入。 */
  const [autoRetry, setAutoRetry] = useState<AutoRetryUiState | null>(null);
  /** 扩展声明式 UI 槽位（status / widget / footer）。 */
  const [uiSlots, setUiSlots] = useState<
    Record<ExtensionUiSlotArea, Record<string, ExtensionUiSlot>>
  >({ status: {}, widget: {}, footer: {} });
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
  // 会话切换/新建代次标识，防止慢请求或异步压缩返回后误覆盖新会话状态。
  const sessionEpochRef = useRef(0);
  // 流执行实例令牌：区分 stop() 清空 abortRef 与新旧流并发重叠，避免遗漏复位 pending 或误杀新流。
  const streamTokenRef = useRef(0);
  // 记录 turn_start 携带的 trigger user_message_id 到新助手占位气泡 ID 的映射，精确定位插队顺序。
  const turnStartBubbleByUserMsgIdRef = useRef<Map<string, string>>(new Map());
  // 记录临时占位气泡 ID 到服务端正式 done.message_id 的别名映射，防止极快结束时 follow_up 定位失配。
  const bubbleIdAliasRef = useRef<Map<string, string>>(new Map());
  // 新会话第一轮结束时，把 __new__ 队列迁到真实会话 id，避免排队消息丢失。
  const migrateQueueRef = useRef(false);
  // 记录已经执行过刷新恢复的工作区 ID，避免在组件重渲染或新建会话后重复回拉。
  const restoredWorkspaceRef = useRef<string | null>(null);

  useEffect(() => {
    writeQueues(queuedByKey);
  }, [queuedByKey]);

  useEffect(() => {
    if (!workspaceId || !conversationId) return;
    writeLastConversation(workspaceId, conversationId);
  }, [workspaceId, conversationId]);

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

  const detachStream = () => {
    abortRef.current?.abort();
    abortRef.current = null;
    setUiSlots({ status: {}, widget: {}, footer: {} });
  };

  const abort = () => {
    if (workspaceId && conversationId) {
      void api.abortConversation(workspaceId, conversationId).catch(() => {});
    }
    detachStream();
  };

  const stopAll = () => {
    // 停止当前流时保留用户尚未发送的排队消息，仅暂停自动出队，避免误清待发队列。
    setQueuePaused(true);
    abort();
  };

  useEffect(() => {
    setMessages([]);
    setConversationId(null);
    setInput("");
    setAttachments([]);
    setUploadingAttachments(false);
    setPending(false);
    setQueuePaused(false);
    setHasEarlier(false);
    setLoadingEarlier(false);
    setInteraction(null);
    setCompaction(null);
    setAutoRetry(null);
    setUiSlots({ status: {}, widget: {}, footer: {} });
    setMessages((prev) =>
      prev.map((item) => (item.toolStreams ? { ...item, toolStreams: undefined } : item)),
    );
    setConversationQuery("");
    setConversationLimit(50);
    lastEventIdRef.current = null;
    resolvedInteractionIdsRef.current.clear();
    turnStartBubbleByUserMsgIdRef.current.clear();
    bubbleIdAliasRef.current.clear();
    sessionEpochRef.current += 1;
    streamTokenRef.current += 1;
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
    const streamToken = ++streamTokenRef.current;
    turnStartBubbleByUserMsgIdRef.current.clear();
    bubbleIdAliasRef.current.clear();
    setCompaction(null);
    setAutoRetry(null);
    const controller = new AbortController();
    abortRef.current = controller;
    let finished = false;
    let currentAssistantId = assistantId;
    let finalizedAssistantId: string | null = null;
    let currentStartedAt = startedAt;

    // 只有仍属于当前流、未被中止且未结束的事件才能写入共享 UI 状态，
    // 避免旧流在新建会话 / 切换 workspace 后仍把压缩提示写回来。
    const isLiveStream = () =>
      !finished && !controller.signal.aborted && abortRef.current === controller;

    const patch = (changes: Partial<UiMessage>) => {
      const targetId = currentAssistantId;
      setMessages((prev) =>
        prev.map((item) => (item.id === targetId ? { ...item, ...changes } : item)),
      );
    };

    // 流提前结束或被中止时：保留已到达内容或步骤，丢弃纯空占位气泡。
    const settle = () => {
      const targetId = finalizedAssistantId ?? currentAssistantId;
      setMessages((prev) =>
        prev.flatMap((item) => {
          if (item.id !== targetId) return [item];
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
              // 收尾时一并丢弃实时增量缓冲，避免半截输出残留在失败气泡上。
              toolStreams: undefined,
              steps: (item.steps ?? []).map((s) =>
                s.status === "running" ? { ...s, status: "error" as const } : s,
              ),
            },
          ];
        }),
      );
    };

    /** 只有同时带 message_id 与 conversation_id 的 done 才是可安全落库的完整载荷。 */
    const isCompleteDone = (
      done: ChatStreamDone | null | undefined,
    ): done is ChatStreamDone =>
      Boolean(done?.message_id && done?.conversation_id);

    const finalizeAssistantMessage = (done: ChatStreamDone) => {
      // 不完整的 done（如 `data: null` 归一化后的 {}）不得写入会话 / 消息状态，
      // 否则会把 conversationId、消息 id、citations 等字段覆盖成 undefined。
      if (!isCompleteDone(done)) return;
      const targetId = currentAssistantId;
      const turnStartedAt = currentStartedAt;
      if (targetId && done.message_id && targetId !== done.message_id) {
        bubbleIdAliasRef.current.set(targetId, done.message_id);
      }
      finalizedAssistantId = done.message_id;
      setConversationId(done.conversation_id);
      setInteraction(null);
      setMessages((prev) => {
        const alreadyExists = prev.some(
          (item) => item.id === done.message_id && item.id !== targetId,
        );
        return prev.flatMap((item) => {
          if (item.id === targetId) {
            if (alreadyExists) return [];
            return [
              {
                ...item,
                id: done.message_id,
                content: done.content ?? item.content,
                elapsedMs: Math.round(performance.now() - turnStartedAt),
                citations: done.citations,
                unverified: done.unverified_refs ?? [],
                changedFiles: done.changed_files ?? [],
                turnCheckpointId: done.turn_checkpoint_id,
                streaming: false,
                steps: (item.steps ?? []).map((s) =>
                  s.status === "running" ? { ...s, status: "done" as const } : s,
                ),
              },
            ];
          }
          if (alreadyExists && item.id === done.message_id) {
            return [
              {
                ...item,
                content: done.content ?? item.content,
                elapsedMs: Math.round(performance.now() - turnStartedAt),
                citations: done.citations,
                unverified: done.unverified_refs ?? [],
                changedFiles: done.changed_files ?? [],
                turnCheckpointId: done.turn_checkpoint_id,
                streaming: false,
                steps: (item.steps ?? []).map((s) =>
                  s.status === "running" ? { ...s, status: "done" as const } : s,
                ),
              },
            ];
          }
          return [item];
        });
      });
      queryClient.invalidateQueries({ queryKey: ["conversations", workspaceId] });
      queryClient.invalidateQueries({
        queryKey: ["context", workspaceId, done.conversation_id],
      });
      queryClient.invalidateQueries({ queryKey: ["tree", workspaceId] });
      // 新回复可能产生新的树节点（含分支摘要），完成后刷新会话树。
      queryClient.invalidateQueries({
        queryKey: ["conversation-tree", workspaceId, done.conversation_id],
      });
      queryClient.invalidateQueries({ queryKey: ["file", workspaceId] });
      queryClient.invalidateQueries({ queryKey: ["symbols", workspaceId] });
      queryClient.invalidateQueries({ queryKey: ["files", workspaceId] });
      queryClient.invalidateQueries({ queryKey: ["git", workspaceId] });
    };

    // 失败尝试的流式正文与未完成片段：服务端已丢弃，前端同步清空，
    // 让重试后的 delta / part 从干净状态继续（retry 与 auto_retry_start 共用）。
    const discardFailedAttempt = () =>
      setMessages((prev) =>
        prev.map((item) => {
          // 使用 currentAssistantId：follow_up 开启新一轮后，重试应清理当前气泡而非首个气泡。
          if (item.id !== currentAssistantId) return item;
          return {
            ...item,
            content: "",
            reasoning: "",
            toolStreams: undefined,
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

    /** 整条消息的实时缓冲清空，供 abort / 重试 / 切会话 / 收尾使用。 */
    const clearToolStreams = () => {
      const targetId = currentAssistantId;
      setMessages((prev) =>
        prev.map((item) =>
          item.id === targetId && item.toolStreams
            ? { ...item, toolStreams: undefined }
            : item,
        ),
      );
    };

    const handlers: ChatStreamHandlers = {
      signal: controller.signal,
      lastEventId: lastEventIdRef.current ?? undefined,
      onEventId: (id) => {
        lastEventIdRef.current = id;
      },
      onMeta: (meta) => {
        if (!isLiveStream()) return;
        setConversationId(meta.conversation_id);
        if (workspaceId && meta.conversation_id) {
          void queryClient.invalidateQueries({ queryKey: ["conversations", workspaceId] });
        }
        if (meta.injection_warnings?.length) {
          patch({ injection: meta.injection_warnings });
        }
        if (meta.skill) {
          patch({ skill: meta.skill });
        }
      },
      onTitleUpdated: (payload) => {
        const targetId = payload.conversation_id;
        const nextTitle = payload.title.trim();
        if (!workspaceId || !targetId || !nextTitle) return;
        queryClient.setQueriesData<Conversation[]>(
          { queryKey: ["conversations", workspaceId] },
          (prev) =>
            prev?.map((item) =>
              item.id === targetId ? { ...item, title: nextTitle } : item,
            ),
        );
        void queryClient.invalidateQueries({ queryKey: ["conversations", workspaceId] });
      },
      onApproval: (approval) => {
        if (!isLiveStream()) return;
        if (resolvedInteractionIdsRef.current.has(approval.id)) return;
        setInteraction({ kind: "approval", data: approval });
      },
      onQuestion: (question) => {
        if (!isLiveStream()) return;
        if (resolvedInteractionIdsRef.current.has(question.id)) return;
        setInteraction({ kind: "question", data: question });
      },
      onStep: (step) => {
        if (!isLiveStream()) return;
        const targetId = currentAssistantId;
        setMessages((prev) =>
          prev.map((item) => {
            if (item.id !== targetId) return item;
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
            } else {
              nextSteps.push(step);
            }
            // step 到达后与缓冲合并：若已结束则清理，避免与 step.output 摘要重复展示。
            const streams = { ...(item.toolStreams ?? {}) };
            const buffered = streams[step.id];
            if (buffered) {
              if (step.status === "done" || step.status === "error") {
                delete streams[step.id];
              } else {
                streams[step.id] = { ...buffered, toolName: step.tool || buffered.toolName };
              }
            }
            return {
              ...item,
              steps: nextSteps,
              toolStreams: Object.keys(streams).length > 0 ? streams : undefined,
            };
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
      onToolUpdate: (update) => {
        // 旧流迟到事件（stop / 新建会话 / 切换会话之后）不得写入流式缓冲。
        if (!isLiveStream()) return;
        const targetId = currentAssistantId;
        setMessages((prev) =>
          prev.map((item) => {
            if (item.id !== targetId) return item;
            const streams = item.toolStreams ?? {};
            const previous = streams[update.tool_call_id];
            // 工具已结束：step.output 最终摘要为准，忽略迟到的增量块。
            // 以已到达的 step 状态为准（缓冲可能已被清理），避免迟到增量复活展示。
            const settledStep = (item.steps ?? []).find(
              (step) =>
                step.id === update.tool_call_id &&
                (step.status === "done" || step.status === "error"),
            );
            if (settledStep) return item;
            const next: ToolStreamState = {
              toolName: previous?.toolName || update.tool_name || "tool",
              chunks: appendToolChunk(previous?.chunks ?? [], update),
            };
            return {
              ...item,
              toolStreams: { ...streams, [update.tool_call_id]: next },
            };
          }),
        );
      },
      onTodo: (items) => {
        if (!isLiveStream()) return;
        patch({ todos: items });
      },
      onDelta: (piece) => {
        if (!isLiveStream()) return;
        const targetId = currentAssistantId;
        setMessages((prev) =>
          prev.map((item) =>
            item.id === targetId ? { ...item, content: item.content + piece } : item,
          ),
        );
      },
      onPart: (part) => {
        if (!isLiveStream()) return;
        const targetId = currentAssistantId;
        setMessages((prev) =>
          prev.map((item) => {
            if (item.id !== targetId) return item;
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
        );
      },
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
      onUiSlot: (payload) => {
        if (!isLiveStream()) return;
        setUiSlots((prev) => {
          const areaMap = { ...(prev[payload.area] ?? {}) };
          if (payload.action === "clear") {
            delete areaMap[payload.slot_id];
          } else if (payload.slot) {
            if (!(payload.slot_id in areaMap)) {
              const keys = Object.keys(areaMap);
              while (keys.length >= 8) {
                const oldest = keys.shift();
                if (oldest !== undefined) delete areaMap[oldest];
              }
            }
            areaMap[payload.slot_id] = payload.slot;
          }
          return { ...prev, [payload.area]: areaMap };
        });
      },
      onReasoning: (piece) => {
        if (!isLiveStream()) return;
        const targetId = currentAssistantId;
        setMessages((prev) =>
          prev.map((item) =>
            item.id === targetId
              ? { ...item, reasoning: (item.reasoning ?? "") + piece }
              : item,
          ),
        );
      },
      onTurnDone: (done) => {
        // 旧流迟到事件（stop / 新建会话 / 切换会话之后）不得再写消息与会话状态。
        if (!isLiveStream()) return;
        // 提示条只在当前回合内有效：回合结束即清空，避免 follow_up 多轮时跨轮残留。
        setCompaction(null);
        setAutoRetry(null);
        clearToolStreams();
        finalizeAssistantMessage(done);
      },
      onTurnStart: (payload) => {
        // 旧流迟到的新轮事件同样不得写入，避免污染当前会话的消息列表。
        if (!isLiveStream()) return;
        // 新一轮开始同样清空上一轮提示（与重连只回放 active_turn_start_seq 之后的
        // 事件语义一致：新一轮不会继承旧轮次的压缩/重试提示）。
        setCompaction(null);
        setAutoRetry(null);
        clearToolStreams();
        // follow_up 开启新一轮：在队列追加的用户消息末尾创建独立的新助手占位气泡。
        const nextAssistantId = crypto.randomUUID();
        for (const uid of payload?.user_message_ids ?? []) {
          if (uid) turnStartBubbleByUserMsgIdRef.current.set(uid, nextAssistantId);
        }
        currentAssistantId = nextAssistantId;
        finalizedAssistantId = null;
        currentStartedAt = performance.now();
        setMessages((prev) => [
          ...prev,
          { id: nextAssistantId, role: "assistant", content: "", streaming: true },
        ]);
      },
      onSteerApplied: (payload) => {
        if (!isLiveStream()) return;
        const appliedIds = new Set(payload.message_ids ?? []);
        setMessages((prev) => {
          let changed = false;
          const next = prev.map((item) => {
            if (item.role !== "user" || item.interjectStatus === "applied") {
              return item;
            }
            if (
              (appliedIds.size > 0 && appliedIds.has(item.id)) ||
              (appliedIds.size === 0 && item.interjectStatus === "pending")
            ) {
              changed = true;
              return { ...item, interjectStatus: "applied" as const };
            }
            return item;
          });
          return changed ? next : prev;
        });
        toast.success(t("chat.interjectApplied"));
      },
      onDone: (done) => {
        if (!isLiveStream()) return;
        finished = true;
        lastEventIdRef.current = null;
        clearToolStreams();
        if (isCompleteDone(done)) {
          finalizeAssistantMessage(done);
        } else {
          // 不完整 done 无法安全落库：按流提前结束收尾，避免气泡永远停在 streaming。
          settle();
        }
      },
    };

    try {
      await invokeStream(handlers);

      if (!finished) {
        // The stream closed without a done event.
        // 旧流已被 stop / 新流 / 切会话取代时不得再收尾，避免把已归属新流的状态写回来。
        if (streamTokenRef.current !== streamToken) return;
        // 流已实际结束：标记终结，阻止后续迟到的 tool_update 等事件复活缓冲。
        finished = true;
        settle();
      }
    } catch (error) {
      if (streamTokenRef.current !== streamToken) {
        return;
      }
      if (controller.signal.aborted) {
        setInteraction(null);
        setUiSlots({ status: {}, widget: {}, footer: {} });
        clearToolStreams();
        settle();
        return;
      }
      const message = error instanceof Error ? error.message : t("chat.requestFailed");
      toast.error(t("chat.failedTitle"), { description: message });
      setInteraction(null);
      setUiSlots({ status: {}, widget: {}, footer: {} });
      const errorTargetId = finalizedAssistantId ?? currentAssistantId;
      setMessages((prev) =>
        prev.map((item) =>
          item.id === errorTargetId
            ? {
                ...item,
                streaming: false,
                failed: true,
                content: item.content || t("chat.failedMessage", { message }),
                toolStreams: undefined,
                steps: (item.steps ?? []).map((s) =>
                  s.status === "running" ? { ...s, status: "error" as const } : s,
                ),
              }
            : item,
        ),
      );
    } finally {
      if (streamTokenRef.current === streamToken) {
        setPending(false);
        setCompaction(null);
        setAutoRetry(null);
      }
      if (abortRef.current === controller) {
        abortRef.current = null;
      }
    }
  };

  /** 断线/刷新后接续运行中会话的 SSE 流：创建或按活跃用户消息锚点精准插入流式占位气泡。 */
  const reconnectRunningConversation = async (
    targetId: string,
    initialMessages: UiMessage[],
    afterSeq = 0,
    expectedEpoch?: number,
    activeUserMessageId?: string,
  ) => {
    if (!workspaceId) return;
    if (expectedEpoch !== undefined && expectedEpoch !== sessionEpochRef.current) return;
    const targetUserIdx = activeUserMessageId
      ? initialMessages.findIndex((item) => item.id === activeUserMessageId)
      : -1;
    const candidate =
      targetUserIdx >= 0
        ? initialMessages[targetUserIdx + 1]
        : initialMessages[initialMessages.length - 1];
    const hasDraftBubble = Boolean(
      targetUserIdx >= 0 && candidate && candidate.role === "assistant",
    );
    const reusePlaceholder = Boolean(
      candidate &&
        candidate.role === "assistant" &&
        (hasDraftBubble || candidate.streaming || !candidate.content.trim()),
    );
    const assistantId = reusePlaceholder ? candidate!.id : crypto.randomUUID();
    if (!reusePlaceholder) {
      const placeholder: UiMessage = {
        id: assistantId,
        role: "assistant",
        content: "",
        streaming: true,
      };
      setMessages((prev) => {
        if (activeUserMessageId) {
          const anchorIdx = prev.findIndex((item) => item.id === activeUserMessageId);
          if (anchorIdx >= 0) {
            return [
              ...prev.slice(0, anchorIdx + 1),
              placeholder,
              ...prev.slice(anchorIdx + 1),
            ];
          }
        }
        return [...prev, placeholder];
      });
    } else {
      // 命中实时落库草稿时先重置为纯净流式起点再重放增量，避免文本与步骤重复拼接。
      setMessages((prev) =>
        prev.map((item) =>
          item.id === assistantId
            ? {
                ...item,
                content: hasDraftBubble ? "" : item.content,
                steps: hasDraftBubble ? [] : item.steps,
                reasoning: hasDraftBubble ? undefined : item.reasoning,
                todos: hasDraftBubble ? undefined : item.todos,
                streaming: true,
                failed: false,
              }
            : item,
        ),
      );
    }
    const startedAt = performance.now();
    await executeAssistantStream(assistantId, startedAt, (handlers) =>
      api.reconnectConversationStream(workspaceId, targetId, {
        ...handlers,
        // 仅重放当前活跃 Turn 之后的未落地增量，避免把已落库的早期 Turn 与已解决卡片重新灌入 UI。
        afterSeq,
      }),
    );
  };

  const startNewSession = () => {
    const prevConversationId = conversationId;
    if (workspaceId) {
      restoredWorkspaceRef.current = workspaceId;
      clearLastConversation(workspaceId);
    }
    sessionEpochRef.current += 1;
    streamTokenRef.current += 1;
    turnStartBubbleByUserMsgIdRef.current.clear();
    bubbleIdAliasRef.current.clear();
    migrateQueueRef.current = false;
    // 切换新建会话时只断开前端 SSE 订阅，让后台运行的会话继续执行并落库。
    detachStream();
    lastEventIdRef.current = null;
    resolvedInteractionIdsRef.current.clear();
    setMessages([]);
    setConversationId(null);
    setInput("");
    setAttachments([]);
    setUploadingAttachments(false);
    setPending(false);
    setQueuePaused(false);
    setHasEarlier(false);
    setLoadingEarlier(false);
    setInteraction(null);
    setCompaction(null);
    setAutoRetry(null);
    setUiSlots({ status: {}, widget: {}, footer: {} });
    setMessages((prev) =>
      prev.map((item) => (item.toolStreams ? { ...item, toolStreams: undefined } : item)),
    );
    if (workspaceId && prevConversationId) {
      void queryClient.invalidateQueries({ queryKey: ["conversations", workspaceId] });
    }
  };

  const openConversation = async (id: string): Promise<boolean> => {
    if (!workspaceId) return false;
    if (pending) {
      // 不静默吞掉刷新请求：告知用户本回合结束后再切换/刷新。
      toast.info(t("chat.switchWhileRunning"));
      return false;
    }
    // 只有真正执行会话切换时才清空上一轮的提示条；pending 期间误点历史项
    // 会被上面的守卫拒绝，不能顺带擦除仍在运行回合的压缩/重试提示。
    setCompaction(null);
    setAutoRetry(null);
    setUiSlots({ status: {}, widget: {}, footer: {} });
    setMessages((prev) =>
      prev.map((item) => (item.toolStreams ? { ...item, toolStreams: undefined } : item)),
    );
    const epoch = ++sessionEpochRef.current;
    turnStartBubbleByUserMsgIdRef.current.clear();
    bubbleIdAliasRef.current.clear();
    resolvedInteractionIdsRef.current.clear();
    migrateQueueRef.current = false;
    detachStream();
    lastEventIdRef.current = null;
    setQueuePaused(false);
    setLoadingEarlier(false);
    setInteraction(null);
    setAttachments([]);
    setUploadingAttachments(false);
    try {
      const hasStatusApi = typeof api.conversationStatus === "function";
      const statusPromise = hasStatusApi
        ? api.conversationStatus(workspaceId, id).catch(() => null)
        : Promise.resolve(null);
      let [status, history] = await Promise.all([
        statusPromise,
        api.messages(workspaceId, id, {
          limit: MESSAGE_PAGE_SIZE,
        }),
      ]);
      if (epoch !== sessionEpochRef.current) return false;

      if (hasStatusApi && status?.running) {
        const statusAfter = await api
          .conversationStatus(workspaceId, id)
          .catch(() => null);
        if (epoch !== sessionEpochRef.current) return false;
        if (statusAfter) {
          const changed =
            statusAfter.active_turn_start_seq !== status.active_turn_start_seq ||
            !statusAfter.running;
          status = statusAfter;
          if (changed) {
            history = await api.messages(workspaceId, id, {
              limit: MESSAGE_PAGE_SIZE,
            });
            if (epoch !== sessionEpochRef.current) return false;
          }
        }
      }

      const uiMessages = history.map(toUiMessage);
      setConversationId(id);
      setMessages(uiMessages);
      setHasEarlier(history.length >= MESSAGE_PAGE_SIZE);

      if (status?.pending_interactions?.length) {
        const restored = toPendingChatInteraction(status.pending_interactions[0]);
        if (restored) setInteraction(restored);
      }
      if (
        status?.running &&
        typeof api.reconnectConversationStream === "function"
      ) {
        void reconnectRunningConversation(
          id,
          uiMessages,
          status.active_turn_start_seq ?? 0,
          epoch,
          status.active_user_message_id || undefined,
        );
      }
      return true;
    } catch (error) {
      if (epoch !== sessionEpochRef.current) return false;
      if (readLastConversation(workspaceId) === id) {
        clearLastConversation(workspaceId);
      }
      toast.error(t("chat.historyFailed"), {
        description: error instanceof Error ? error.message : undefined,
      });
      return false;
    }
  };

  /** CR-18：以当前最早一条为游标向前回补一页，插到列表头部。 */
  const loadEarlier = async () => {
    if (!workspaceId || !conversationId || pending || loadingEarlier) return;
    const epoch = sessionEpochRef.current;
    const oldest = messages[0];
    if (!oldest) return;
    setLoadingEarlier(true);
    try {
      const older = await api.messages(workspaceId, conversationId, {
        limit: MESSAGE_PAGE_SIZE,
        before: oldest.id,
      });
      if (epoch !== sessionEpochRef.current) return;
      setMessages((prev) => {
        const known = new Set(prev.map((item) => item.id));
        const prepend = older
          .map(toUiMessage)
          .filter((item) => !known.has(item.id));
        return [...prepend, ...prev];
      });
      setHasEarlier(older.length >= MESSAGE_PAGE_SIZE);
    } catch (error) {
      if (epoch !== sessionEpochRef.current) return;
      toast.error(t("chat.historyFailed"), {
        description: error instanceof Error ? error.message : undefined,
      });
    } finally {
      if (epoch === sessionEpochRef.current) {
        setLoadingEarlier(false);
      }
    }
  };

  useEffect(() => {
    if (!workspaceId || pending) return;
    const pendingId = consumePendingConversation(workspaceId);
    if (pendingId) {
      restoredWorkspaceRef.current = workspaceId;
      void openConversation(pendingId);
    } else if (restoredWorkspaceRef.current !== workspaceId && conversationId === null) {
      restoredWorkspaceRef.current = workspaceId;
      const savedId = readLastConversation(workspaceId);
      if (savedId) {
        void openConversation(savedId);
      }
    }
    const handler = (event: Event) => {
      const detail = (event as CustomEvent<PendingConversation>).detail;
      if (
        detail?.workspaceId === workspaceId &&
        detail.conversationId &&
        !pending
      ) {
        consumePendingConversation(workspaceId);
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

  const addImageFiles = async (files: FileList | File[]) => {
    if (!workspaceId) return;
    const picked = Array.from(files);
    if (!picked.length) return;
    const remainingSlots = MAX_IMAGE_COUNT - attachments.length;
    if (remainingSlots <= 0) {
      toast.error(t("chat.imageMaxCount"));
      return;
    }
    const candidates: File[] = [];
    for (const file of picked) {
      const mime = (file.type || "").toLowerCase();
      if (!ALLOWED_IMAGE_MIMES.has(mime)) {
        toast.error(t("chat.imageInvalidType"), { description: file.name });
        continue;
      }
      if (file.size > MAX_IMAGE_BYTES) {
        toast.error(t("chat.imageTooLarge"), { description: file.name });
        continue;
      }
      if (candidates.length >= remainingSlots) {
        toast.error(t("chat.imageMaxCount"));
        break;
      }
      candidates.push(file);
    }
    if (!candidates.length) return;
    const epoch = sessionEpochRef.current;
    setUploadingAttachments(true);
    try {
      for (const file of candidates) {
        const preparedImg = await compressImageIfNeeded(file);
        if (epoch !== sessionEpochRef.current) return;
        const uploaded = await api.uploadChatAttachment(workspaceId, {
          name: preparedImg.name,
          mime_type: preparedImg.mimeType,
          data_url: preparedImg.dataUrl,
        });
        if (epoch !== sessionEpochRef.current) return;
        setAttachments((prev) =>
          prev.length >= MAX_IMAGE_COUNT
            ? prev
            : [...prev, { ...uploaded, preview_url: preparedImg.dataUrl }],
        );
      }
    } catch (error) {
      if (epoch !== sessionEpochRef.current) return;
      toast.error(error instanceof Error ? error.message : t("chat.requestFailed"));
    } finally {
      if (epoch === sessionEpochRef.current) {
        setUploadingAttachments(false);
      }
    }
  };

  const removeAttachment = (attachmentId: string) => {
    setAttachments((prev) => prev.filter((item) => item.id !== attachmentId));
  };

  const clearAttachments = () => setAttachments([]);

  const runStream = async (
    text: string,
    options: {
      regenerate?: boolean;
      editMessageId?: string;
      attachments?: ChatAttachment[];
    } = {},
  ) => {
    const outgoingAttachments = options.attachments ?? [];
    if ((!text && outgoingAttachments.length === 0) || pending || !workspaceId) return;
    // 发起新发送时推进会话代次，防止尚未返回的异步恢复请求反过来覆盖刚发出的消息。
    sessionEpochRef.current += 1;
    if (conversationId === null) migrateQueueRef.current = true;
    // 新一轮对话流序号从 1 重新开始，必须清空上一轮残留的 lastEventId。
    lastEventIdRef.current = null;
    if (options.regenerate || options.editMessageId) {
      setUiSlots({ status: {}, widget: {}, footer: {} });
    }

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
        {
          id: crypto.randomUUID(),
          role: "user",
          content: text,
          createdAt: new Date().toISOString(),
          ...(outgoingAttachments.length ? { attachments: outgoingAttachments } : {}),
        },
        placeholder,
      ];
    });
    setInput("");
    if (outgoingAttachments.length && !options.regenerate && !options.editMessageId) {
      setAttachments([]);
    }

    const isPlanSlashCmd = /^\/(?:plan|计划)(?:\s+|$)/i.test(text);
    if (isPlanSlashCmd && !usePlanModeStore.getState().enabled) {
      usePlanModeStore.getState().setEnabled(true);
    }

    let activeConv = conversationId
      ? conversations.data?.find((item) => item.id === conversationId)
      : undefined;
    if (conversationId && !activeConv) {
      const matchedQueries = queryClient.getQueriesData<Conversation[]>({
        queryKey: ["conversations", workspaceId],
      });
      for (const [, list] of matchedQueries) {
        const hit = list?.find((item) => item.id === conversationId);
        if (hit) {
          activeConv = hit;
          break;
        }
      }
    }
    const isExistingConversation = Boolean(conversationId);
    const hasBoundModel = Boolean(
      activeConv &&
        (activeConv.model_id ||
          activeConv.model_profile_id ||
          activeConv.model_provider),
    );
    const cachedAi = queryClient.getQueryData<AIConfig>(["ai-config"])?.llm;
    const sessionProfileId = hasBoundModel
      ? activeConv?.model_profile_id || undefined
      : isExistingConversation
        ? undefined
        : cachedAi?.profile_id || undefined;
    const sessionProvider = hasBoundModel
      ? activeConv?.model_provider || undefined
      : isExistingConversation
        ? undefined
        : cachedAi?.provider || undefined;
    const sessionModel = hasBoundModel
      ? activeConv?.model_id || undefined
      : isExistingConversation
        ? undefined
        : cachedAi?.model || undefined;
    const sessionThinking = hasBoundModel
      ? activeConv?.thinking_level || undefined
      : isExistingConversation
        ? undefined
        : cachedAi?.thinking_level || undefined;
    await executeAssistantStream(assistantId, startedAt, (handlers) =>
      api.chatStream(
        workspaceId,
        {
          message: text,
          ...(outgoingAttachments.length
            ? {
                attachments: outgoingAttachments.map((att) => ({
                  id: att.id,
                  name: att.name,
                  mime_type: att.mime_type,
                  size_bytes: att.size_bytes,
                  url: att.url,
                })),
              }
            : {}),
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
          ...(sessionThinking ? { thinking_level: sessionThinking } : {}),
          ...(sessionProfileId ? { profile_id: sessionProfileId } : {}),
          ...(sessionProvider ? { provider: sessionProvider } : {}),
          ...(sessionModel ? { model: sessionModel } : {}),
        },
        handlers,
      ),
    );
  };

  // 回答生成中继续输入：先入队，当前流结束后自动发送下一条（手工停止后暂停自动出队）。
  // 分支切换在途时同样暂停出队，避免把排队消息发送到即将被替换的分支。
  useEffect(() => {
    if (blockSend || pending || queuePaused || !workspaceId || !queued.length) return;
    const next = queued[0];
    updateCurrentQueue((items) => items.filter((item) => item.id !== next.id));
    void runStream(next.text);
    // runStream 读取当前渲染的最新状态，队列由 pending/queued 驱动。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [blockSend, pending, queuePaused, queued, workspaceId, currentQueueKey]);

  const send = async (override?: string, opts?: { includeAttachments?: boolean }) => {
    // 分支切换提交期间不接受新消息，避免与切换后的消息视图竞争。
    if (blockSend) return;
    const text = (override ?? input).trim();
    const useAttachments = override === undefined || Boolean(opts?.includeAttachments);
    const pendingAttachments = useAttachments ? attachments : [];
    if (!text && pendingAttachments.length === 0) return;
    setQueuePaused(false);
    if (pending) {
      if (pendingAttachments.length > 0) {
        toast.info("任务运行中暂不支持随追问发送图片，请等待完成后再发");
        return;
      }
      if (!workspaceId || !text) return;
      // 统一将运行中的排队消息放入「后续消息」面板，当前流完成后自动按序出队发送，
      // 避免尚未发送的追问提前混入聊天历史或显示为普通气泡。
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
    await runStream(text, { attachments: pendingAttachments });
  };

  const removeQueued = (id: string) => {
    updateCurrentQueue((items) => items.filter((item) => item.id !== id));
  };

  const editQueued = (id: string, nextText: string) => {
    const trimmed = nextText.trim();
    if (!trimmed) {
      removeQueued(id);
      return;
    }
    updateCurrentQueue((items) =>
      items.map((item) => (item.id === id ? { ...item, text: trimmed } : item)),
    );
  };

  const promoteQueued = (id: string) => {
    const target = queued.find((item) => item.id === id);
    if (!target) return;
    updateCurrentQueue((items) => items.filter((item) => item.id !== id));
    if (pending && conversationId && workspaceId) {
      void interject(target.text);
      return;
    }
    setQueuePaused(false);
    void runStream(target.text);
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
      setMessages((prev) => [
        ...prev,
        {
          id: result.message_id,
          role: "user",
          content: text,
          createdAt: new Date().toISOString(),
          interjectStatus: "pending",
        },
      ]);
      setInput("");
      toast.info(t("chat.interjectSent"));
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
    if (lastUser) {
      await runStream(lastUser.content, {
        regenerate: true,
        attachments: lastUser.attachments,
      });
    }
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
            require_isolation: useIsolationModeStore.getState().enabled,
            terminal_shell: useUiPrefs.getState().terminalShell,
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
    attachments,
    uploadingAttachments,
    addImageFiles,
    removeAttachment,
    clearAttachments,
    pending,
    compaction,
    autoRetry,
    uiSlots,
    planMode,
    setPlanMode,
    approvePlan,
    // CR-18：消息游标分页（"加载更早"）。
    hasEarlier,
    loadingEarlier,
    loadEarlier,
    queued,
    queuePaused,
    removeQueued,
    editQueued,
    promoteQueued,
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
