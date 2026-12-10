import { askApiToken, getApiToken } from "@/lib/auth";
import { readSSE } from "@/lib/sse";
import type {
  AIConfig,
  AIConfigUpdate,
  AIRegistryView,
  AITestRequest,
  AITestResult,
  BenchmarkRun,
  ChangedFile,
  ChatAttachment,
  ChatMessage,
  ChatResponse,
  Citation,
  CodeSymbol,
  ContextStats,
  ExecTrustState,
  ExtensionUiSlotEvent,
  Conversation,
  ConsoleDone,
  ConsoleInfo,
  ConversationTrace,
  FileContent,
  FileEntry,
  FileNode,
  FsList,
  FsRoot,
  GitDiff,
  GitStatus,
  HarnessProjectionResponse,
  HarnessProjectionTarget,
  Health,
  ImpactResult,
  IndexJob,
  IndexStats,
  ModelEntry,
  ModelFetchResult,
  ModelSwitchRequest,
  MCPServer,
  MemoryDeleteResult,
  MemoryEntry,
  MemoryList,
  MemoryReflectResult,
  MemorySearchResult,
  Overview,
  UsageSummary,
  Reference,
  RepoMap,
  SandboxStatus,
  SearchHit,
  Skill,
  SkillDetail,
  TestRun,
  ThinkingLevel,
  TrajectoryProjectionResponse,
  Workspace,
  Worktree,
} from "@/lib/types";

const API_BASE = import.meta.env.VITE_API_BASE ?? "/api";

/** 拼接带可选 API Token 的对话图片访问地址，供 `<img>` 直接加载受保护资源。 */
export function chatAttachmentSrc(url: string): string {
  if (!url) return "";
  if (url.startsWith("data:") || url.startsWith("blob:")) return url;
  const token = getApiToken();
  if (!token) return url;
  const sep = url.includes("?") ? "&" : "?";
  return `${url}${sep}token=${encodeURIComponent(token)}`;
}

/** 拼接工作区原始图片/SVG 预览地址，供 `<img>` 安全加载并附带可选 API Token。 */
export function workspaceFileRawUrl(workspaceId: string, path: string, rev?: number): string {
  const base = `${API_BASE}/workspaces/${workspaceId}/file/raw${query({ path, v: rev })}`;
  return chatAttachmentSrc(base);
}

/** 拼接工作区静态 HTML 预览地址，供 `<iframe>` 安全加载并附带可选 API Token。 */
export function workspaceFilePreviewUrl(
  workspaceId: string,
  path: string,
  rev?: number,
): string {
  const encodedPath = path
    .replace(/^\/+/, "")
    .split("/")
    .map((seg) => encodeURIComponent(seg))
    .join("/");
  const base = `${API_BASE}/workspaces/${workspaceId}/preview/${encodedPath}${query({ v: rev })}`;
  return chatAttachmentSrc(base);
}

export interface ChatStreamMeta {
  conversation_id: string;
  citations: Citation[];
  injection_warnings?: string[];
  skill?: string | null;
}

export interface ChatStreamDone {
  conversation_id: string;
  message_id: string;
  citations: Citation[];
  unverified_refs?: string[];
  /** 补全引用后的最终文本；流式过程中收到的是短路径版本。 */
  content?: string;
  rewritten_refs?: number;
  changed_files?: ChangedFile[];
  /** 本轮增量文件检查点 ID，用于一键撤回本轮全部改动。 */
  turn_checkpoint_id?: string;
}

/** 上下文溢出 / length 恢复触发的强制压缩生命周期。 */
export interface ChatStreamCompaction {
  status: "start" | "end";
  reason: string;
  applied: boolean;
  tokens_before: number;
  tokens_after: number;
  detail: string;
}

/** 上下文恢复完成后对同一次模型调用的重试通知。 */
export interface ChatStreamRetry {
  reason: string;
  attempt: number;
}

/** 限流 / mid-stream 断流触发的自动重试开始。 */
export interface ChatStreamAutoRetryStart {
  attempt: number;
  max_attempts: number;
  delay_s: number;
  reason: string;
}

/** 自动重试生命周期结束。 */
export interface ChatStreamAutoRetryEnd {
  attempt: number;
  status: "succeeded" | "failed" | "aborted";
  error: string;
}

export interface ChatStep {
  /** 片段粒度：reasoning / text 片段带 kind 与 text；工具步骤没有。 */
  kind?: "reasoning" | "text";
  text?: string;
  id: string;
  tool: string;
  status: "running" | "done" | "error";
  /** 工具步骤摘要或参数（thinking 存 {text} 全文）。 */
  args?: string | { text?: string };
  summary?: string;
  /** 工具执行输出预览（供点击展开工具行查看）。 */
  output?: string;
  agent_type?: "explorer" | "locator" | "verifier" | string;
  checkpoint_id?: string;
  diff?: string;
  diagnostics?: Array<{
    file?: string;
    line?: number;
    col?: number;
    message?: string;
    severity?: "error" | "warning";
  }>;
  enforcement?: string;
  duration_s?: number;
  returncode?: number;
  metrics?: {
    tokens_consumed?: number;
    tokens_returned?: number;
    compression_ratio?: string;
  };
}

/** 工具执行期实时输出的来源流；非法值由 SSE 分发归一化为 stdout。 */
export type ChatToolStream = "stdout" | "stderr";

/** 工具执行期实时输出增量（SSE 事件 tool_update）。 */
export interface ChatStreamToolUpdate {
  tool_call_id: string;
  tool_name: string;
  /** 本次增量文本，不是全量输出。 */
  partial_output: string;
  /** 同一次工具调用内单调递增的块序号，用于去重与排序。 */
  sequence: number;
  stream: ChatToolStream;
}

/** 单块增量输出，按 sequence 去重后有序展示。 */
export interface ToolStreamChunk {
  sequence: number;
  text: string;
  stream: ChatToolStream;
}

export interface ChatTodoItem {
  content: string;
  status: "pending" | "in_progress" | "completed";
}

export interface ChatApproval {
  id: string;
  tool: string;
  args?: string;
  server?: string;
  /** 是否允许提供“本会话同类放行”按钮（高危红线或不可解析调用为 false）。 */
  can_allow_session?: boolean;
  risk_level?: "read_only" | "standard" | "dangerous" | string;
}

export interface ChatQuestion {
  id: string;
  question: string;
  options: string[];
  allow_free_text?: boolean;
}

export interface ConversationStatus {
  running: boolean;
  finished: boolean;
  last_seq: number;
  active_turn_start_seq?: number;
  active_user_message_id?: string;
  pending_interactions: Array<{
    id: string;
    kind: "approval" | "question";
    payload: Record<string, unknown>;
    created_at?: number;
  }>;
  session_approval_rules?: Array<Record<string, unknown>>;
}

export interface CheckpointItem {
  id?: string;
  checkpoint_id?: string;
  files: string[];
  created_at: number;
  label?: string;
  reason?: string;
  kind?: "step" | "turn" | string;
  turn_id?: string | null;
  file_count?: number;
}

export interface CheckpointDiffFile {
  path: string;
  status: "added" | "modified" | "deleted" | "unchanged" | string;
  original: string;
  modified: string;
  binary: boolean;
  existed_before: boolean;
  exists_now: boolean;
  additions: number;
  deletions: number;
}

export interface CheckpointDiffResponse {
  checkpoint_id: string;
  kind: string;
  label: string;
  created_at?: number | null;
  total_additions: number;
  total_deletions: number;
  changed_count: number;
  files: CheckpointDiffFile[];
}

export interface WorktreeChangedFile {
  path: string;
  status: string;
  committed?: boolean;
}

export interface ConversationWorktreeStatus {
  active: boolean;
  kind: "workspace" | "worktree";
  workspace_root?: string;
  root_path: string;
  branch: string;
  base_commit: string;
  changed_files: WorktreeChangedFile[];
  diff: string;
  diff_truncated: boolean;
  created_at?: number | null;
}

export interface ConversationWorktreeMergeResult {
  merged: boolean;
  changed_files: string[];
  branch: string;
  commit?: string;
  cleaned_up: boolean;
  message: string;
}

export interface ConversationWorktreeDiscardResult {
  discarded: boolean;
  branch: string;
  worktree_path?: string;
  message: string;
}

/** 会话树节点：扁平结构，靠 parent_id 还原成树。 */
export interface ConversationTreeNode {
  id: string;
  parent_id: string | null;
  /** 节点类型（如 message / summary），由后端定义，前端原样展示。 */
  kind: string;
  /** 消息角色（user / assistant 等），非消息节点可能为 null。 */
  role: string | null;
  /** 节点内容预览，前端负责截断展示。 */
  preview: string;
  created_at: number;
  label?: string;
  session_info?: { title?: string; description?: string } | null;
  /** 关联的 DB 消息 ID（用于用户消息无损回溯定位节点）。 */
  message_id?: string | null;
  /** 是否为仅有工具调用而无正文的中间助手步。 */
  is_tool_turn?: boolean;
}

export interface ConversationTree {
  active_entry_id: string | null;
  nodes: ConversationTreeNode[];
}

export interface ConversationBranchSwitchResult {
  conversation_id: string;
  entry_id: string;
  /** 切换时是否额外生成了分支摘要。 */
  summary_added: boolean;
}

export interface ChatStreamHandlers {
  onMeta?: (payload: ChatStreamMeta) => void;
  /** 首轮由 LLM 异步提炼出简洁会话标题时实时推送。 */
  onTitleUpdated?: (payload: { conversation_id: string; title: string }) => void;
  onApproval?: (payload: ChatApproval) => void;
  onQuestion?: (payload: ChatQuestion) => void;
  onStep?: (step: ChatStep) => void;
  /** 工具执行期实时增量输出（bash / run_tests）；约 100ms 节流。 */
  onToolUpdate?: (update: ChatStreamToolUpdate) => void;
  onTodo?: (items: ChatTodoItem[]) => void;
  onDelta?: (text: string) => void;
  /** 推理模型的思考过程增量（折叠展示）。 */
  onReasoning?: (text: string) => void;
  /** 有序过程片段（思考 / 中间正文 / 过渡语归档），用于交错展示。 */
  onPart?: (part: { kind: "reasoning" | "text" | "promote_text"; id?: string; text: string }) => void;
  /** 队列后续指令（follow_up）触发新一轮时，前一轮助手消息完成落库回调。 */
  onTurnDone?: (payload: ChatStreamDone) => void;
  /** 队列后续指令开启新一轮生成时的通知。 */
  onTurnStart?: (payload: { turn_index: number; user_message_ids?: string[] }) => void;
  /** 运行中插话（steering）已被代理循环正式吸收并进入上下文。 */
  onSteerApplied?: (payload: { message_ids: string[]; texts?: string[] }) => void;
  /** 压缩生命周期（start / end），用于轻量状态提示。 */
  onCompaction?: (payload: ChatStreamCompaction) => void;
  /** 失败尝试已丢弃、即将重试；前端应清空该气泡已流式的正文与过程片段。 */
  onRetry?: (payload: ChatStreamRetry) => void;
  /** 自动重试开始：同样需要丢弃失败尝试已流式的正文与过程片段。 */
  onAutoRetryStart?: (payload: ChatStreamAutoRetryStart) => void;
  /** 自动重试结束（成功 / 失败 / 取消），用于轻量状态提示。 */
  onAutoRetryEnd?: (payload: ChatStreamAutoRetryEnd) => void;
  /** 扩展声明式 UI 槽位增量更新（status / widget / footer）。 */
  onUiSlot?: (payload: ExtensionUiSlotEvent) => void;
  onDone?: (payload: ChatStreamDone) => void;
  onEventId?: (id: string) => void;
  lastEventId?: string | number;
  signal?: AbortSignal;
}

export interface ConsoleStreamHandlers {
  onMeta?: (info: ConsoleInfo) => void;
  onOutput?: (text: string, stream: "stdout" | "stderr") => void;
  onDone?: (done: ConsoleDone) => void;
  onError?: (message: string) => void;
  signal?: AbortSignal;
}

export class ApiError extends Error {
  status: number;
  code: string;

  constructor(status: number, code: string, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
  }
}

/** 非 JSON 错误页（代理返回 HTML 等）时的可读错误，而不是裸 SyntaxError。 */
function parseJsonBody(text: string): unknown {
  if (!text) return null;
  try {
    return JSON.parse(text);
  } catch {
    throw new ApiError(502, "non_json_response", `Unexpected non-JSON response: ${text.slice(0, 120)}`);
  }
}

/** 请求默认超时：挂起的请求不再永久等待（审计后 CR-19）。 */
const DEFAULT_TIMEOUT_MS = 60_000;

function mergeTimeout(init?: RequestInit): RequestInit {
  const timeout = AbortSignal.timeout(DEFAULT_TIMEOUT_MS);
  return { ...init, signal: init?.signal ? AbortSignal.any([init.signal, timeout]) : timeout };
}

async function request<T>(
  path: string,
  init?: RequestInit,
  retried = false,
): Promise<T> {
  const token = getApiToken();
  const response = await fetch(`${API_BASE}${path}`, {
    ...mergeTimeout(init),
    headers: {
      "Content-Type": "application/json",
      ...(token ? { "X-API-Token": token } : {}),
      ...(init?.headers ?? {}),
    },
  });

  if (response.status === 401 && !retried) {
    const token = await askApiToken();
    if (token) return request<T>(path, init, true);
  }

  if (response.status === 204) {
    return undefined as T;
  }

  const text = await response.text();
  let payload: unknown;
  try {
    payload = parseJsonBody(text);
  } catch (error) {
    if (response.ok) throw error;
    throw new ApiError(response.status, "request_failed", `Request failed with ${response.status}`);
  }

  if (!response.ok) {
    const detail = (payload as Record<string, any> | null)?.detail;
    const error = (payload as Record<string, any> | null)?.error;
    const message =
      error?.message ??
      (typeof detail === "string"
        ? detail
        : Array.isArray(detail)
          ? detail[0]?.msg
          : Array.isArray(detail?.errors)
            ? detail.errors
                .map((item: { path?: string; message?: string }) =>
                  item?.path ? `${item.path}: ${item.message ?? ""}` : (item?.message ?? "")
                )
                .filter(Boolean)
                .join("; ") || null
            : null) ??
      `Request failed with ${response.status}`;
    throw new ApiError(response.status, error?.code ?? "request_failed", message);
  }
  return payload as T;
}

/** 发起支持 401 令牌重签、Last-Event-ID 与错误解码的 SSE 请求。 */
async function fetchSseResponse(
  path: string,
  options: {
    method: "GET" | "POST";
    body?: unknown;
    lastEventId?: string | number;
    signal?: AbortSignal;
  },
): Promise<Response> {
  const url = `${API_BASE}${path}`;
  const buildHeaders = () => {
    const headers: Record<string, string> = {
      Accept: "text/event-stream",
    };
    if (options.body !== undefined) {
      headers["Content-Type"] = "application/json";
    }
    if (options.lastEventId !== undefined && String(options.lastEventId) !== "") {
      headers["Last-Event-ID"] = String(options.lastEventId);
    }
    const token = getApiToken();
    if (token) {
      headers["X-API-Token"] = token;
    }
    return headers;
  };
  const makeInit = (): RequestInit => ({
    method: options.method,
    headers: buildHeaders(),
    ...(options.body !== undefined ? { body: JSON.stringify(options.body) } : {}),
    signal: options.signal,
  });

  let response = await fetch(url, makeInit());
  if (response.status === 401) {
    const token = await askApiToken();
    if (token) {
      response = await fetch(url, makeInit());
    }
  }
  if (!response.ok) {
    let message = `Request failed with ${response.status}`;
    let code = "request_failed";
    try {
      const payload = await response.json();
      message =
        payload?.error?.message ??
        (typeof payload?.detail === "string" ? payload.detail : message);
      code = payload?.error?.code ?? code;
    } catch {
      /* non-JSON error body */
    }
    throw new ApiError(response.status, code, message);
  }
  if (!response.body) {
    throw new ApiError(502, "stream_unavailable", "Streaming is not supported");
  }
  return response;
}

async function openEventStream(
  path: string,
  body: unknown,
  signal?: AbortSignal,
): Promise<Response> {
  return fetchSseResponse(path, { method: "POST", body, signal });
}

/** 消费聊天 SSE 响应流，统一解析事件编号并分发各类型业务事件。 */
export async function _consumeChatStreamResponse(
  response: Response,
  handlers: ChatStreamHandlers,
): Promise<void> {
  if (!response.body) {
    throw new ApiError(502, "stream_unavailable", "Streaming is not supported");
  }

  let failure: Error | null = null;

  const dispatch = (
    event: string,
    payload: Record<string, unknown> | null | undefined,
  ) => {
    // `data: null` 会解析出 null；统一归一化为空对象，避免任一分支抛异常中断流。
    // turn_done / turn_start 也必须使用 data，否则 finalizeAssistantMessage(null) 会抛 TypeError。
    const data = payload ?? {};
    if (event === "meta") handlers.onMeta?.(data as unknown as ChatStreamMeta);
    else if (event === "title_updated") {
      handlers.onTitleUpdated?.({
        conversation_id: String(data.conversation_id ?? ""),
        title: String(data.title ?? ""),
      });
    } else if (event === "approval") handlers.onApproval?.(data as unknown as ChatApproval);
    else if (event === "question") handlers.onQuestion?.(data as unknown as ChatQuestion);
    else if (event === "step") handlers.onStep?.(data as unknown as ChatStep);
    else if (event === "tool_update") {
      // 后端约 100ms 节流推送增量块；字段缺失或类型异常时退回安全默认值，
      // 避免脏 payload 让下游 step / sequence 状态机抛异常中断流。
      const sequence = Number(data.sequence);
      handlers.onToolUpdate?.({
        tool_call_id: typeof data.tool_call_id === "string" ? data.tool_call_id : "",
        tool_name: typeof data.tool_name === "string" ? data.tool_name : "",
        partial_output: typeof data.partial_output === "string" ? data.partial_output : "",
        sequence: Number.isFinite(sequence) ? Math.max(0, Math.trunc(sequence)) : 0,
        stream: data.stream === "stderr" ? "stderr" : "stdout",
      });
    } else if (event === "todo") {
      handlers.onTodo?.((data.items ?? []) as ChatTodoItem[]);
    } else if (event === "delta") handlers.onDelta?.(String(data.text ?? ""));
    else if (event === "reasoning") handlers.onReasoning?.(String(data.text ?? ""));
    else if (event === "part") {
      const kind = String(data.kind ?? "");
      if (kind === "reasoning" || kind === "text" || kind === "promote_text") {
        handlers.onPart?.({
          kind,
          id: typeof data.id === "string" ? data.id : undefined,
          text: String(data.text ?? ""),
        });
      }
    } else if (event === "turn_done") handlers.onTurnDone?.(data as unknown as ChatStreamDone);
    else if (event === "turn_start") {
      // 与其余分支一致传递归一化后的 data，避免 `data: null` 时下游访问字段抛 TypeError。
      handlers.onTurnStart?.(
        data as unknown as { turn_index: number; user_message_ids?: string[] },
      );
    } else if (event === "steer_applied") {
      const ids = Array.isArray(data.message_ids)
        ? data.message_ids.filter((item): item is string => typeof item === "string")
        : [];
      const texts = Array.isArray(data.texts)
        ? data.texts.filter((item): item is string => typeof item === "string")
        : [];
      handlers.onSteerApplied?.({ message_ids: ids, texts });
    } else if (event === "compaction") {
      // 强制压缩生命周期：字段缺失时退回安全默认值，避免未知 payload 中断流。
      handlers.onCompaction?.({
        status: data.status === "end" ? "end" : "start",
        reason: typeof data.reason === "string" ? data.reason : "",
        applied: data.applied === true,
        tokens_before:
          typeof data.tokens_before === "number" ? data.tokens_before : 0,
        tokens_after:
          typeof data.tokens_after === "number" ? data.tokens_after : 0,
        detail: typeof data.detail === "string" ? data.detail : "",
      });
    } else if (event === "retry") {
      handlers.onRetry?.({
        reason: typeof data.reason === "string" ? data.reason : "",
        attempt: typeof data.attempt === "number" ? data.attempt : 1,
      });
    } else if (event === "auto_retry_start") {
      handlers.onAutoRetryStart?.({
        attempt: typeof data.attempt === "number" ? data.attempt : 0,
        max_attempts:
          typeof data.max_attempts === "number" ? data.max_attempts : 0,
        delay_s: typeof data.delay_s === "number" ? data.delay_s : 0,
        reason: typeof data.reason === "string" ? data.reason : "",
      });
    } else if (event === "auto_retry_end") {
      // 与 compaction 一致：非法 status 统一归一到合法枚举（后端默认 succeeded）。
      handlers.onAutoRetryEnd?.({
        attempt: typeof data.attempt === "number" ? data.attempt : 0,
        status:
          data.status === "failed" || data.status === "aborted"
            ? data.status
            : "succeeded",
        error: typeof data.error === "string" ? data.error : "",
      });
    } else if (event === "ui_slot") {
      const area =
        data.area === "status" || data.area === "widget" || data.area === "footer"
          ? data.area
          : null;
      const slotId = typeof data.slot_id === "string" ? data.slot_id.trim().slice(0, 120) : "";
      if (area && slotId) {
        const action = data.action === "clear" ? "clear" : "upsert";
        let sanitizedSlot: ExtensionUiSlotEvent["slot"];
        if (action === "upsert" && data.slot && typeof data.slot === "object" && !Array.isArray(data.slot)) {
          const raw = data.slot as Record<string, unknown>;
          const rawTone = raw.tone;
          const tone =
            rawTone === "info" || rawTone === "success" || rawTone === "warning" || rawTone === "danger"
              ? rawTone
              : "neutral";
          const progress =
            typeof raw.progress === "number" && Number.isFinite(raw.progress)
              ? Math.max(0, Math.min(1, raw.progress))
              : undefined;
          const items = Array.isArray(raw.items)
            ? raw.items
                .slice(0, 16)
                .filter(
                  (entry): entry is Record<string, unknown> =>
                    Boolean(entry) && typeof entry === "object" && !Array.isArray(entry),
                )
                .map((entry) => ({
                  label: typeof entry.label === "string" ? entry.label.slice(0, 80) : String(entry.label ?? "").slice(0, 80),
                  value: typeof entry.value === "string" ? entry.value.slice(0, 160) : String(entry.value ?? "").slice(0, 160),
                }))
            : undefined;
          sanitizedSlot = {
            id: typeof raw.id === "string" && raw.id.trim() ? raw.id.trim().slice(0, 120) : slotId,
            area,
            title: typeof raw.title === "string" ? raw.title.slice(0, 160) : undefined,
            text: typeof raw.text === "string" ? raw.text.slice(0, 1000) : undefined,
            badge: typeof raw.badge === "string" ? raw.badge.slice(0, 60) : undefined,
            tone,
            ...(progress !== undefined ? { progress } : {}),
            ...(items && items.length > 0 ? { items } : {}),
          };
        }
        handlers.onUiSlot?.({
          action,
          area,
          slot_id: slotId,
          slot: sanitizedSlot,
        });
      }
    } else if (event === "done") handlers.onDone?.(data as unknown as ChatStreamDone);
    else if (event === "error") {
      failure = new Error(String(data.message ?? "stream failed"));
    }
  };

  for await (const message of readSSE(response)) {
    if (message.id && handlers.onEventId) {
      handlers.onEventId(message.id);
    }
    dispatch(message.event, message.payload);
  }

  if (failure) throw failure;
}

async function readEventStream(
  response: Response,
  onEvent: (event: string, payload: Record<string, unknown>) => void,
): Promise<void> {
  for await (const message of readSSE(response)) {
    try {
      onEvent(message.event, message.payload);
    } catch {
      /* 保持既有语义：单个回调异常不影响后续帧 */
    }
  }
}

// ------------------------------------------------------------------ OAuth 登录

/** OAuth 登录流程类型：PKCE 授权码或设备码。 */
export type OAuthFlow = "pkce" | "device_code";

/** 支持 OAuth 登录的供应商。 */
export interface OAuthProviderView {
  id: string;
  label: string;
  flow: OAuthFlow;
  scopes: string[];
  redirect_uri: string;
  /** 是否配置了 OAuth client_id；未配置时不可发起登录。 */
  configured: boolean;
}

/** Device Code 发起结果。 */
export interface OAuthDeviceStart {
  provider: string;
  device_code: string;
  user_code: string;
  verification_uri: string;
  verification_uri_complete?: string | null;
  expires_in: number;
  interval: number;
}

/** Device Code 轮询 / PKCE 兑换的统一结果状态。 */
export type OAuthExchangeStatus =
  | "pending"
  | "slow_down"
  | "authorized"
  | "expired"
  | "denied";

/** OAuth 授权结果（Device 轮询可能返回中间状态）。 */
export interface OAuthExchangeOut {
  status: OAuthExchangeStatus;
  provider: string;
  expires_at?: number | null;
  scope?: string;
  detail?: string;
  interval?: number | null;
}

/** PKCE 发起结果。 */
export interface OAuthPkceStart {
  provider: string;
  authorize_url: string;
  state: string;
  code_verifier: string;
  redirect_uri: string;
  expires_in: number;
}

/** 持久化 OAuth 令牌的只读状态（不含明文令牌）。 */
export interface OAuthStatus {
  auth_type: string;
  provider: string;
  has_token: boolean;
  token_hint?: string | null;
  expires_at?: number | null;
  scope: string;
  configured: boolean;
  refresher_available: boolean;
}

function query(
  params: Record<string, string | number | boolean | undefined>,
): string {
  const search = new URLSearchParams();
  Object.entries(params).forEach(([key, value]) => {
    if (value !== undefined && value !== "") search.set(key, String(value));
  });
  const value = search.toString();
  return value ? `?${value}` : "";
}

export const api = {
  health: () => request<Health>("/health"),

  aiConfig: () => request<AIConfig>("/ai/config"),
  aiRegistry: () => request<AIRegistryView>("/ai/registry"),
  refreshAiRegistry: (body?: {
    provider_id?: string;
    profile_id?: string;
    force?: boolean;
  }) =>
    request<AIRegistryView>("/ai/registry/refresh", {
      method: "POST",
      body: JSON.stringify(body ?? { force: true }),
    }),
  updatePickerVisibility: (body: {
    profile_id: string;
    model_id?: string | null;
    visible: boolean;
  }) =>
    request<AIRegistryView>("/ai/picker-visibility", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  switchModel: (body: ModelSwitchRequest) =>
    request<AIConfig>("/ai/switch", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  benchmarkRuns: (suite?: string) =>
    request<BenchmarkRun[]>(`/benchmarks/runs${query({ suite })}`),
  updateAIConfig: (body: AIConfigUpdate) =>
    request<AIConfig>("/ai/config", {
      method: "PUT",
      body: JSON.stringify(body),
    }),
  testAIConfig: (body: AITestRequest) =>
    request<AITestResult>("/ai/test", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  /** 列出支持 OAuth 登录的供应商。 */
  oauthProviders: () => request<OAuthProviderView[]>("/ai/oauth/providers"),
  /** 发起 Device Code 登录，获取用户码与验证地址。 */
  oauthDeviceStart: (body: { provider: string }) =>
    request<OAuthDeviceStart>("/ai/oauth/device/start", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  /** 轮询 Device Code 授权状态。 */
  oauthDevicePoll: (body: { provider: string; device_code: string }) =>
    request<OAuthExchangeOut>("/ai/oauth/device/poll", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  /** 发起 PKCE 授权码登录，获取授权链接与 code_verifier。 */
  oauthPkceStart: (body: { provider: string; redirect_uri?: string }) =>
    request<OAuthPkceStart>("/ai/oauth/pkce/start", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  /** 用授权码 + code_verifier 兑换并持久化令牌；state 为后端一次性句柄，必填。 */
  oauthPkceExchange: (body: {
    provider: string;
    code: string;
    code_verifier: string;
    redirect_uri?: string;
    state: string;
  }) =>
    request<OAuthExchangeOut>("/ai/oauth/pkce/exchange", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  /** 查询已持久化 OAuth 令牌状态（仅掩码提示）。 */
  oauthStatus: () => request<OAuthStatus>("/ai/oauth/status"),

  fsRoots: () => request<FsRoot[]>("/fs/roots"),
  addFsRoot: (path: string) =>
    request<FsRoot>("/fs/roots", {
      method: "POST",
      body: JSON.stringify({ path }),
    }),
  removeFsRoot: (path: string) =>
    request<void>(`/fs/roots${query({ path })}`, { method: "DELETE" }),
  fsList: (path?: string, scope?: "roots" | "all") =>
    request<FsList>(`/fs/list${query({ path, scope })}`),

  listWorkspaces: () => request<Workspace[]>("/workspaces"),
  getWorkspace: (id: string) => request<Workspace>(`/workspaces/${id}`),
  createLocalWorkspace: (body: {
    path: string;
    name?: string;
    trust_root?: boolean;
    trust_parent?: boolean;
  }) =>
    request<Workspace>("/workspaces/local", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  cloneWorkspace: (body: { git_url: string; name?: string; branch?: string }) =>
    request<Workspace>("/workspaces/clone", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  renameWorkspace: (id: string, name: string) =>
    request<Workspace>(`/workspaces/${id}`, {
      method: "PATCH",
      body: JSON.stringify({ name }),
    }),
  deleteWorkspace: (id: string) =>
    request<void>(`/workspaces/${id}`, { method: "DELETE" }),

  execTrust: (id: string) =>
    request<ExecTrustState>(`/workspaces/${id}/exec-trust`),
  setExecTrust: (id: string, trusted: boolean) =>
    request<ExecTrustState>(`/workspaces/${id}/exec-trust`, {
      method: "POST",
      body: JSON.stringify({ trusted }),
    }),

  modelEntries: (provider?: string) =>
    request<ModelEntry[]>(`/ai/models${query({ provider })}`),
  fetchModels: (body: {
    provider_id: string;
    base_url?: string;
    api_key?: string;
    profile_id?: string;
    protocol?: string;
    auth_type?: string;
  }) =>
    request<ModelFetchResult>("/ai/models/fetch", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  upsertModels: (
    provider_id: string,
    items: Array<{
      model_id: string;
      display_name?: string;
      modality: string;
      context_tokens?: number | null;
      max_output_tokens?: number | null;
      enabled?: boolean;
      source?: string;
    }>,
  ) =>
    request<ModelEntry[]>("/ai/models", {
      method: "PUT",
      body: JSON.stringify({ provider_id, items }),
    }),
  deleteModelEntry: (entryId: string) =>
    request<void>(`/ai/models/${entryId}`, { method: "DELETE" }),

  startIndex: (id: string, force = false) =>
    request<IndexJob>(`/workspaces/${id}/index`, {
      method: "POST",
      body: JSON.stringify({ force }),
    }),
  indexStats: (id: string) => request<IndexStats>(`/workspaces/${id}/index`),
  repoMap: (id: string) => request<RepoMap>(`/workspaces/${id}/map`),
  indexJobs: (id: string) => request<IndexJob[]>(`/workspaces/${id}/index/jobs`),
  indexJob: (id: string, jobId: string) =>
    request<IndexJob>(`/workspaces/${id}/index/jobs/${jobId}`),

  tree: (id: string, path = "", depth = 1) =>
    request<FileNode>(`/workspaces/${id}/tree${query({ path, depth })}`),
  file: (id: string, path: string) =>
    request<FileContent>(`/workspaces/${id}/file${query({ path })}`),
  files: (id: string, q = "", limit = 40) =>
    request<FileEntry[]>(`/workspaces/${id}/files${query({ q, limit })}`),
  saveFile: (id: string, path: string, content: string) =>
    request<FileContent>(`/workspaces/${id}/file?path=${encodeURIComponent(path)}`, {
      method: "PUT",
      body: JSON.stringify({ content }),
    }),
  gitStatus: (id: string, base?: string) =>
    request<GitStatus>(
      `/workspaces/${id}/git${base ? `?base=${encodeURIComponent(base)}` : ""}`,
    ),
  gitDiff: (id: string, path: string, base?: string) =>
    request<GitDiff>(
      `/workspaces/${id}/git/diff?path=${encodeURIComponent(path)}${
        base ? `&base=${encodeURIComponent(base)}` : ""
      }`,
    ),
  worktrees: (id: string) => request<Worktree[]>(`/workspaces/${id}/worktrees`),
  createWorktree: (id: string, body: { name: string; base?: string }) =>
    request<Worktree>(`/workspaces/${id}/worktrees`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  removeWorktree: (id: string, path: string, force = false) =>
    request<void>(
      `/workspaces/${id}/worktrees?path=${encodeURIComponent(path)}&force=${force}`,
      { method: "DELETE" },
    ),
  openWorktree: (id: string, path: string) =>
    request<Workspace>(
      `/workspaces/${id}/worktrees/open?path=${encodeURIComponent(path)}`,
      { method: "POST" },
    ),
  symbols: (id: string, path: string) =>
    request<CodeSymbol[]>(`/workspaces/${id}/symbols${query({ path })}`),
  searchSymbols: (id: string, q: string) =>
    request<CodeSymbol[]>(`/workspaces/${id}/symbols/search${query({ q })}`),
  references: (id: string, symbolId: string, direction: "in" | "out" = "in") =>
    request<Reference[]>(
      `/workspaces/${id}/symbols/${symbolId}/references${query({ direction })}`,
    ),
  symbolImpact: (id: string, symbolId: string, depth = 2, direction: "in" | "out" | "both" = "in") =>
    request<ImpactResult>(
      `/workspaces/${id}/symbols/${symbolId}/impact${query({ depth, direction })}`,
    ),
  searchCode: (id: string, q: string, topK = 8) =>
    request<SearchHit[]>(`/workspaces/${id}/search${query({ q, top_k: topK })}`),

  chat: (
    id: string,
    body: {
      message: string;
      conversation_id?: string;
      top_k?: number;
      approval_mode?: "ask" | "auto" | "full";
      plan_mode?: boolean;
      require_isolation?: boolean;
      terminal_shell?: "powershell" | "pwsh" | "bash" | "git_bash" | "cmd" | "sh" | "zsh";
    },
  ) =>
    request<ChatResponse>(`/workspaces/${id}/chat`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  interject: (id: string, conversationId: string, message: string) =>
    request<{ ok: boolean; message_id: string }>(
      `/workspaces/${id}/chat/interject`,
      {
        method: "POST",
        body: JSON.stringify({ conversation_id: conversationId, message }),
      },
    ),
  followUp: (id: string, conversationId: string, message: string) =>
    request<{ ok: boolean; message_id: string }>(
      `/workspaces/${id}/chat/follow-up`,
      {
        method: "POST",
        body: JSON.stringify({ conversation_id: conversationId, message }),
      },
    ),
  uploadChatAttachment: (
    id: string,
    body: { name: string; mime_type: string; data_url: string },
  ) =>
    request<ChatAttachment>(`/workspaces/${id}/chat/attachments`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  chatStream: async (
    id: string,
    body: {
      message: string;
      attachments?: Array<{
        id: string;
        name: string;
        mime_type: string;
        size_bytes: number;
        url: string;
      }>;
      conversation_id?: string;
      top_k?: number;
      path?: string;
      regenerate?: boolean;
      edit_message_id?: string;
      approval_mode?: "ask" | "auto" | "full";
      plan_mode?: boolean;
      require_isolation?: boolean;
      terminal_shell?: "powershell" | "pwsh" | "bash" | "git_bash" | "cmd" | "sh" | "zsh";
      thinking_level?: ThinkingLevel;
      profile_id?: string;
      provider?: string;
      model?: string;
    },
    handlers: ChatStreamHandlers,
  ): Promise<void> => {
    const response = await fetchSseResponse(`/workspaces/${id}/chat/stream`, {
      method: "POST",
      body,
      lastEventId: handlers.lastEventId,
      signal: handlers.signal,
    });
    await _consumeChatStreamResponse(response, handlers);
  },
  /** 查询指定会话后台任务运行态、最后事件序号与挂起交互。 */
  conversationStatus: (workspaceId: string, conversationId: string) =>
    request<ConversationStatus>(
      `/workspaces/${workspaceId}/conversations/${conversationId}/status`,
    ),
  /** 断线/刷新重连正在运行的会话 SSE 流并按序号增量补齐事件。 */
  reconnectConversationStream: async (
    workspaceId: string,
    conversationId: string,
    handlers: ChatStreamHandlers & { afterSeq?: number },
  ): Promise<void> => {
    const response = await fetchSseResponse(
      `/workspaces/${workspaceId}/conversations/${conversationId}/stream${query({
        after_seq: handlers.afterSeq,
      })}`,
      {
        method: "GET",
        lastEventId: handlers.lastEventId,
        signal: handlers.signal,
      },
    );
    await _consumeChatStreamResponse(response, handlers);
  },
  /** 批准当前计划并退出只读规划模式，在原会话中流式推进执行。 */
  approvePlanStream: async (
    workspaceId: string,
    conversationId: string,
    body: {
      plan_text?: string;
      feedback?: string;
      approval_mode?: "ask" | "auto" | "full";
      require_isolation?: boolean;
      terminal_shell?: string;
    },
    handlers: ChatStreamHandlers,
  ): Promise<void> => {
    const response = await fetchSseResponse(
      `/workspaces/${workspaceId}/conversations/${conversationId}/approve-plan`,
      {
        method: "POST",
        body,
        lastEventId: handlers.lastEventId,
        signal: handlers.signal,
      },
    );
    await _consumeChatStreamResponse(response, handlers);
  },
  memoryEntries: (
    id: string,
    params: {
      query?: string;
      kind?: string;
      scope?: string;
      pinned?: boolean;
      limit?: number;
      offset?: number;
    } = {},
  ) =>
    request<MemoryList>(
      `/workspaces/${id}/memory/entries${query({
        query: params.query,
        kind: params.kind,
        scope: params.scope,
        pinned: params.pinned,
        limit: params.limit,
        offset: params.offset,
      })}`,
    ),
  createMemory: (
    id: string,
    body: {
      kind: string;
      title: string;
      content: string;
      files?: string[];
      tags?: string[];
      importance?: number;
      pinned?: boolean;
      scope?: string;
    },
  ) =>
    request<MemoryEntry>(`/workspaces/${id}/memory/entries`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  updateMemory: (
    id: string,
    entryId: string,
    body: {
      kind?: string;
      title?: string;
      content?: string;
      files?: string[];
      tags?: string[];
      importance?: number;
      pinned?: boolean;
    },
  ) =>
    request<MemoryEntry>(`/workspaces/${id}/memory/entries/${entryId}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  deleteMemory: (id: string, entryId: string, hard = false) =>
    request<MemoryDeleteResult>(
      `/workspaces/${id}/memory/entries/${entryId}${query({ hard })}`,
      { method: "DELETE" },
    ),
  searchMemory: (
    id: string,
    body: {
      query: string;
      kind?: string;
      scope?: string;
      pinned?: boolean;
      limit?: number;
    },
  ) =>
    request<MemorySearchResult>(`/workspaces/${id}/memory/search`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  reflectMemory: (id: string, force = true) =>
    request<MemoryReflectResult>(
      `/workspaces/${id}/memory/reflect${query({ force })}`,
      { method: "POST" },
    ),

  skills: (id: string) => request<Skill[]>(`/workspaces/${id}/skills`),
  skill: (id: string, name: string) =>
    request<SkillDetail>(`/workspaces/${id}/skills/${encodeURIComponent(name)}`),
  createSkill: (
    id: string,
    body: {
      name: string;
      description?: string;
      body?: string;
      allowed_tools?: string[];
      context?: string;
      content?: string;
      overwrite?: boolean;
    },
  ) =>
    request<{ name: string; path: string }>(`/workspaces/${id}/skills`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  updateSkill: (
    id: string,
    name: string,
    body: {
      name?: string;
      description?: string;
      body?: string;
      allowed_tools?: string[];
      context?: string;
      content?: string;
    },
  ) =>
    request<{ name: string; path: string }>(
      `/workspaces/${id}/skills/${encodeURIComponent(name)}`,
      { method: "PATCH", body: JSON.stringify(body) },
    ),
  deleteSkill: (id: string, name: string) =>
    request<void>(`/workspaces/${id}/skills/${encodeURIComponent(name)}`, {
      method: "DELETE",
    }),
  mcpServers: (id: string) => request<MCPServer[]>(`/workspaces/${id}/mcp`),
  createMcpServer: (
    id: string,
    body: {
      name: string;
      command?: string;
      args?: string[];
      env?: Record<string, string>;
      url?: string;
      enabled?: boolean;
      require_approval?: boolean;
      overwrite?: boolean;
    },
  ) =>
    request<{ name: string; path: string }>(`/workspaces/${id}/mcp/servers`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  updateMcpServer: (
    id: string,
    name: string,
    body: {
      command?: string;
      args?: string[];
      env?: Record<string, string>;
      url?: string;
      enabled?: boolean;
      require_approval?: boolean;
    },
  ) =>
    request<{ name: string; path: string }>(
      `/workspaces/${id}/mcp/servers/${encodeURIComponent(name)}`,
      { method: "PATCH", body: JSON.stringify(body) },
    ),
  deleteMcpServer: (id: string, name: string) =>
    request<void>(`/workspaces/${id}/mcp/servers/${encodeURIComponent(name)}`, {
      method: "DELETE",
    }),
  resolveInteraction: (
    id: string,
    interactionId: string,
    body: { approved?: boolean; answer?: string; scope?: "once" | "session" },
  ) =>
    request<{ ok: boolean }>(`/workspaces/${id}/chat/interactions/${interactionId}`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  conversations: (id: string, archived = false, q = "", limit = 50, offset = 0) => {
    const params = new URLSearchParams();
    if (archived) params.set("archived", "true");
    if (q.trim()) params.set("q", q.trim());
    if (limit !== 50) params.set("limit", String(limit));
    if (offset) params.set("offset", String(offset));
    const suffix = params.toString() ? `?${params.toString()}` : "";
    return request<Conversation[]>(`/workspaces/${id}/conversations${suffix}`);
  },
  renameConversation: (id: string, conversationId: string, title: string) =>
    request<Conversation>(
      `/workspaces/${id}/conversations/${conversationId}`,
      { method: "PATCH", body: JSON.stringify({ title }) },
    ),
  compactConversation: (id: string, conversationId: string) =>
    request<{ compacted: number; summary_count: number; summary: string }>(
      `/workspaces/${id}/conversations/${conversationId}/compact`,
      { method: "POST" },
    ),
  exportConversation: async (
    id: string,
    conversationId: string,
    format: "md" | "json" = "md",
    retried = false,
  ): Promise<string> => {
    const token = getApiToken();
    const response = await fetch(
      `${API_BASE}/workspaces/${id}/conversations/${conversationId}/export?fmt=${format}`,
      {
        ...mergeTimeout(),
        headers: token ? { "X-API-Token": token } : {},
      },
    );
    if (response.status === 401 && !retried) {
      const nextToken = await askApiToken();
      if (nextToken) return api.exportConversation(id, conversationId, format, true);
    }
    if (!response.ok) throw new Error(`export failed: ${response.status}`);
    return response.text();
  },
  setConversationGoal: (id: string, conversationId: string, goal: string) =>
    request<Conversation>(`/workspaces/${id}/conversations/${conversationId}/goal`, {
      method: "PUT",
      body: JSON.stringify({ goal }),
    }),
  updateConversationModel: (
    id: string,
    conversationId: string,
    body: {
      profile_id?: string | null;
      provider?: string | null;
      model?: string | null;
      thinking_level?: ThinkingLevel | null;
    },
  ) =>
    request<Conversation>(`/workspaces/${id}/conversations/${conversationId}/model`, {
      method: "PUT",
      body: JSON.stringify(body),
    }),
  abortConversation: (id: string, conversationId: string) =>
    request<{ aborted: boolean }>(
      `/workspaces/${id}/conversations/${conversationId}/abort`,
      { method: "POST" },
    ),
  sendFeedback: (id: string, message: string, conversationId?: string, rating = "") =>
    request<{ ok: boolean; path: string }>(`/workspaces/${id}/feedback`, {
      method: "POST",
      body: JSON.stringify({ conversation_id: conversationId ?? null, message, rating }),
    }),
  forkConversation: (id: string, conversationId: string, messageId?: string) =>
    request<Conversation>(
      `/workspaces/${id}/conversations/${conversationId}/fork`,
      { method: "POST", body: JSON.stringify({ message_id: messageId ?? null }) },
    ),
  archiveConversation: (id: string, conversationId: string, archived = true) =>
    request<Conversation>(
      `/workspaces/${id}/conversations/${conversationId}/archive`,
      { method: "POST", body: JSON.stringify({ archived }) },
    ),
  purgeArchived: (id: string, olderThanDays = 30) =>
    request<{ deleted: number }>(
      `/workspaces/${id}/conversations/archived?older_than_days=${olderThanDays}`,
      { method: "DELETE" },
    ),
  deleteConversation: (id: string, conversationId: string, force = false) =>
    request<void>(
      `/workspaces/${id}/conversations/${conversationId}${force ? "?force=true" : ""}`,
      {
        method: "DELETE",
      },
    ),
  contextStats: (id: string, conversationId: string) =>
    request<ContextStats>(
      `/workspaces/${id}/conversations/${conversationId}/context`,
    ),
  /** 查询按轮次与步骤组织的会话完整运行轨迹（含耗时与工具 Schema）。 */
  conversationTrace: (id: string, conversationId: string) =>
    request<ConversationTrace>(
      `/workspaces/${id}/conversations/${conversationId}/trace`,
    ),
  messages: (
    id: string,
    conversationId: string,
    opts: { limit?: number; before?: string } = {},
  ) =>
    request<ChatMessage[]>(
      `/workspaces/${id}/conversations/${conversationId}/messages${query(opts)}`,
    ),

  // Harness v2 H5：投影只读查询（docs/54）。run 流的 stream_id == run_id。
  // target 为 "trajectory" 时返回精确的 TrajectoryProjectionState 类型；
  // 其余 target 返回通用 envelope（chat / session-list 的 state 形状另行定义）。
  harnessProjection: ((
    streamId: string,
    target: HarnessProjectionTarget = "trajectory",
  ): Promise<HarnessProjectionResponse> =>
    request<HarnessProjectionResponse>(
      `/harness/streams/${encodeURIComponent(streamId)}/projection/${target}`,
    )) as {
    (streamId: string, target: "trajectory"): Promise<TrajectoryProjectionResponse>;
    (streamId: string, target: HarnessProjectionTarget): Promise<HarnessProjectionResponse>;
  },

  runTests: (id: string, body: { target?: string; timeout_seconds?: number }) =>
    request<TestRun>(`/workspaces/${id}/tests/run`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  listTests: (id: string) => request<TestRun[]>(`/workspaces/${id}/tests`),
  consoleInfo: (id: string) => request<ConsoleInfo>(`/workspaces/${id}/console`),
  consoleStream: async (
    id: string,
    body: { command: string; cwd?: string; timeout_seconds?: number },
    handlers: ConsoleStreamHandlers,
  ) => {
    const response = await openEventStream(
      `/workspaces/${id}/console/stream`,
      body,
      handlers.signal,
    );
    await readEventStream(response, (event, payload) => {
      if (event === "meta") handlers.onMeta?.(payload as unknown as ConsoleInfo);
      else if (event === "stdout" || event === "stderr") {
        handlers.onOutput?.(String(payload.text ?? ""), event);
      } else if (event === "done") {
        handlers.onDone?.(payload as unknown as ConsoleDone);
      } else if (event === "error") {
        handlers.onError?.(String(payload.message ?? "console failed"));
      }
    });
  },
  generateTests: (id: string, body: { target: string; timeout_seconds?: number }) =>
    request<TestRun>(`/workspaces/${id}/tests/generate`, {
      method: "POST",
      body: JSON.stringify(body),
    }),

  usage: (workspaceId?: string, days = 30) =>
    request<UsageSummary>(`/metrics/usage${query({ workspace_id: workspaceId, days })}`),
  overview: (workspaceId?: string) =>
    request<Overview>(`/metrics/overview${query({ workspace_id: workspaceId })}`),
  sandboxStatus: () => request<SandboxStatus>("/sandbox/status"),
  setSandboxMode: (mode: "subprocess" | "docker") =>
    request<SandboxStatus>("/sandbox/mode", {
      method: "PUT",
      body: JSON.stringify({ mode }),
    }),

  restoreCheckpoint: (
    workspaceId: string,
    conversationId: string,
    checkpointId: string,
    options?: { paths?: string[] },
  ) =>
    request<{
      ok?: boolean;
      status?: string;
      restored?: string[];
      restored_files?: string[];
      checkpoint_id?: string;
      redo_checkpoint_id?: string | null;
      message?: string;
    }>(
      `/workspaces/${workspaceId}/conversations/${conversationId}/checkpoints/${checkpointId}/restore`,
      options?.paths?.length
        ? { method: "POST", body: JSON.stringify({ paths: options.paths }) }
        : { method: "POST" },
    ),

  getCheckpointDiff: (
    workspaceId: string,
    conversationId: string,
    checkpointId: string,
  ) =>
    request<CheckpointDiffResponse>(
      `/workspaces/${workspaceId}/conversations/${conversationId}/checkpoints/${checkpointId}/diff`,
    ),

  checkpoints: (workspaceId: string, conversationId: string) =>
    request<
      | CheckpointItem[]
      | {
          checkpoints: CheckpointItem[];
        }
    >(`/workspaces/${workspaceId}/conversations/${conversationId}/checkpoints`),

  getConversationWorktree: (
    workspaceId: string,
    conversationId: string,
    includeDiff = true,
  ) =>
    request<ConversationWorktreeStatus>(
      `/workspaces/${workspaceId}/conversations/${conversationId}/worktree${query({
        include_diff: includeDiff,
      })}`,
    ),

  enableConversationWorktree: (
    workspaceId: string,
    conversationId: string,
    body: { name?: string; base?: string } = {},
  ) =>
    request<ConversationWorktreeStatus>(
      `/workspaces/${workspaceId}/conversations/${conversationId}/worktree`,
      {
        method: "POST",
        body: JSON.stringify(body),
      },
    ),

  mergeConversationWorktree: (
    workspaceId: string,
    conversationId: string,
    body: { cleanup?: boolean } = { cleanup: true },
  ) =>
    request<ConversationWorktreeMergeResult>(
      `/workspaces/${workspaceId}/conversations/${conversationId}/worktree/merge`,
      {
        method: "POST",
        body: JSON.stringify(body),
      },
    ),

  discardConversationWorktree: (
    workspaceId: string,
    conversationId: string,
    force = true,
  ) =>
    request<ConversationWorktreeDiscardResult>(
      `/workspaces/${workspaceId}/conversations/${conversationId}/worktree${query({
        force,
      })}`,
      { method: "DELETE" },
    ),

  // 会话树 / 分支切换（后端 chat router 前缀为 /workspaces/{workspace_id}）。
  getConversationTree: (workspaceId: string, conversationId: string) =>
    request<ConversationTree>(
      `/workspaces/${workspaceId}/conversations/${conversationId}/tree`,
    ),

  switchConversationBranch: (
    workspaceId: string,
    conversationId: string,
    entryId: string,
    summary: boolean,
  ) =>
    request<ConversationBranchSwitchResult>(
      `/workspaces/${workspaceId}/conversations/${conversationId}/branch`,
      {
        method: "POST",
        body: JSON.stringify({ entry_id: entryId, summary }),
      },
    ),
};
