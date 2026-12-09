export type WorkspaceSource = "local" | "git" | "zip";
export type RunState =
  | "pending"
  | "running"
  | "waiting_approval"
  | "completed"
  | "failed"
  | "cancelled";

export interface Workspace {
  id: string;
  name: string;
  root_path: string;
  source_type: WorkspaceSource;
  git_url: string | null;
  git_branch: string | null;
  status: string;
  primary_language: string | null;
  languages: string[];
  active_index_job_id: string | null;
  error_message: string | null;
  last_opened_at: string | null;
  created_at: string;
  updated_at: string;
}

/** 仓库级执行配置（hooks/mcp/skills）的信任状态。 */
export interface ExecTrustState {
  trusted: boolean;
  global_allow: boolean;
}

/** Token 用量（/metrics/usage）：对话与多智能体两条链路按天聚合。 */
export interface UsageBucket {
  date: string;
  chat_in: number;
  chat_out: number;
  agent_in: number;
  agent_out: number;
}

export interface UsageSummary {
  days: number;
  totals: { tokens_in: number; tokens_out: number; total: number };
  chat: { tokens_in: number; tokens_out: number };
  agent: { tokens_in: number; tokens_out: number };
  series: UsageBucket[];
}

/** 模型目录（CR·模型配置）：供应商下已登记的模型与元数据。 */
export type ModelModality = "chat" | "vision" | "embedding";

export interface ModelEntry {
  id: string;
  provider_id: string;
  model_id: string;
  display_name: string;
  modality: ModelModality;
  context_tokens: number | null;
  max_output_tokens: number | null;
  enabled: boolean;
  source: string;
}

export interface ModelPricing {
  input_per_token?: number;
  output_per_token?: number;
  cache_read_per_token?: number;
  cache_write_per_token?: number;
}

export interface ModelFetchItem {
  model_id: string;
  known: boolean;
  suggested_modality: ModelModality;
  suggested_context_tokens: number | null;
  suggested_max_output_tokens: number | null;
  display_name?: string;
  is_reasoning?: boolean | null;
  reasoning_levels?: string[] | null;
  input_modalities?: string[] | null;
  supports_vision?: boolean | null;
  pricing?: ModelPricing | null;
}

export interface ModelFetchResult {
  provider_id: string;
  base_url: string;
  models: ModelFetchItem[];
  error: string;
}

export interface IndexJob {
  id: string;
  workspace_id: string;
  status: string;
  commit_sha: string | null;
  file_count: number;
  indexed_file_count: number;
  symbol_count: number;
  chunk_count: number;
  relation_count: number;
  resolved_count: number;
  ambiguous_count: number;
  unresolved_count: number;
  error_message: string | null;
  stats: Record<string, unknown>;
  started_at: string | null;
  finished_at: string | null;
  created_at: string;
}

export interface IndexStats {
  index_job_id: string | null;
  status: string;
  files: number;
  symbols: number;
  chunks: number;
  relations: number;
  resolved: number;
  ambiguous: number;
  unresolved: number;
  languages: Record<string, number>;
  finished_at: string | null;
}

export interface FileNode {
  name: string;
  path: string;
  type: "file" | "dir";
  language: string | null;
  size_bytes: number;
  children: FileNode[] | null;
}

export interface FileEntry {
  path: string;
  language: string | null;
}

export interface GitChange {
  status: string;
  path: string;
  old_path?: string;
  additions?: number;
  deletions?: number;
}

export interface GitStatus {
  available: boolean;
  branch: string;
  changes: GitChange[];
  commits: { sha: string; subject: string }[];
  error: string;
  base?: string;
}

export interface GitDiff {
  available: boolean;
  path: string;
  old_path: string;
  status: string;
  original: string;
  modified: string;
  binary: boolean;
  truncated: boolean;
  error: string;
  base?: string;
}

export interface Worktree {
  path: string;
  branch: string;
  head: string;
  name: string;
  primary: boolean;
  detached: boolean;
  locked: boolean;
  bare: boolean;
  managed: boolean;
}

export interface FileContent {
  path: string;
  language: string | null;
  content: string;
  size_bytes: number;
  line_count: number;
  truncated: boolean;
  is_binary: boolean;
}

export interface CodeSymbol {
  id: string;
  name: string;
  qualified_name: string;
  kind: string;
  language: string;
  path: string;
  start_line: number;
  end_line: number;
  signature: string | null;
  docstring: string | null;
}

export interface Reference {
  relation_type: string;
  resolution_status: string;
  path: string;
  symbol_name: string;
  qualified_name: string;
  start_line: number;
  end_line: number;
}

export interface SearchHit {
  chunk_id: string;
  path: string;
  start_line: number;
  end_line: number;
  score: number;
  sources: string[];
  symbol_name: string | null;
  preview: string;
}

export interface Citation {
  path: string;
  start_line: number;
  end_line: number;
  score: number;
  symbol_name: string | null;
}

export interface ChangedFile {
  path: string;
  status: string;
  old_path?: string;
  additions?: number;
  deletions?: number;
}

export interface ChatResponse {
  conversation_id: string;
  message_id: string;
  content: string;
  citations: Citation[];
  unverified_refs?: string[];
  injection_warnings?: string[];
  skill?: string | null;
  agent_run_id: string | null;
  changed_files?: ChangedFile[];
}

export interface Conversation {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
  archived_at?: string | null;
  model_profile_id?: string | null;
  model_provider?: string | null;
  model_id?: string | null;
  thinking_level?: ThinkingLevel | null;
}

export interface ChatAttachment {
  id: string;
  name: string;
  mime_type: string;
  size_bytes: number;
  url: string;
  /** 本地上传后的瞬时 Data URL 预览（未落库或尚未拉取列表前立即可见） */
  preview_url?: string;
}

export interface ChatMessage {
  id: string;
  role: "user" | "assistant" | "system";
  content: string;
  attachments?: ChatAttachment[];
  citations: Citation[];
  steps?: {
    id: string;
    tool: string;
    status: "running" | "done" | "error";
    args?: string;
    summary?: string;
  }[];
  todos?: { content: string; status: "pending" | "in_progress" | "completed" }[];
  changed_files?: ChangedFile[];
  agent_run_id?: string | null;
  run_status?: string | null;
  created_at: string;
  /** 消息级缓存读取 token 数（对齐后端 MessageOut，旧数据可能缺省）。 */
  cache_read_tokens?: number;
  /** 消息级缓存写入 token 数（对齐后端 MessageOut，旧数据可能缺省）。 */
  cache_write_tokens?: number;
  /** 消息级费用（美元，对齐后端 MessageOut，旧数据可能缺省）。 */
  cost_usd?: number;
}

export interface AgentRun {
  id: string;
  workspace_id: string;
  conversation_id: string | null;
  task_type: string;
  agent_mode: "multi" | "single" | "supervisor";
  status: RunState;
  goal: string;
  plan: Array<Record<string, unknown>>;
  result: Record<string, unknown>;
  budget: Record<string, unknown>;
  started_at: string | null;
  finished_at: string | null;
  created_at: string;
}

export interface AgentDiff {
  run_id: string;
  status: "none" | "proposed" | "applied" | "rejected";
  diff: string;
  files: string[];
  iterations: number;
  applied: boolean;
  note: string;
}

export interface PrDraft {
  title: string;
  body: string;
  branch: string;
  base: string;
  remote: string;
  files: string[];
  can_create: boolean;
  note: string;
  pr_url: string;
  pr_number: number | null;
}

export interface PrCheck {
  name: string;
  status: string;
  conclusion: string;
  url: string;
  started_at: string;
  completed_at: string;
}

export interface PrChecks {
  available: boolean;
  url: string;
  checks: PrCheck[];
  note: string;
}

export interface PrCreateResult {
  url: string;
  number: number | null;
  branch: string;
}

export interface AgentTestReport {
  run_id: string;
  status: string;
  passed: boolean;
  language: string;
  exit_code: number | null;
  summary: Record<string, unknown>;
  stdout: string;
  stderr: string;
  duration_ms: number;
  affected_tests?: { path: string; distance: number; via: string }[];
  test_target?: string | null;
}

export interface ToolCall {
  id: string;
  tool_name: string;
  arguments: Record<string, unknown>;
  result: Record<string, unknown>;
  status: string;
  duration_ms: number;
}

export interface AgentStep {
  id: string;
  agent: string;
  step_index: number;
  status: string;
  input_summary: string;
  output: Record<string, unknown>;
  tokens_in: number;
  tokens_out: number;
  cost_usd: number;
  started_at: string | null;
  finished_at: string | null;
  tool_calls?: ToolCall[];
}

export interface RunDetail extends AgentRun {
  steps: AgentStep[];
  blackboard: Record<string, unknown>;
}

export interface RunEvent {
  seq: number;
  type: string;
  run_id: string;
  payload: Record<string, unknown>;
  at: string;
}

// ---- Harness v2 H5：投影只读接口（docs/54）----
// 后端：GET /api/harness/streams/{stream_id}/projection/{target}（只读，不落库）。
// state 字段与 backend/app/harness/projections.py 的 trajectory_fold 产出对齐。

export type HarnessProjectionTarget = "chat" | "trajectory" | "session-list";

export interface TrajectoryProjectionNode {
  /** pending/running/completed/failed/cancelled/blocked/superseded/needs_human */
  status: string;
  /** node/started 次数（含失败重试） */
  attempts?: number;
  started_at_seq?: number | null;
  finished_seq?: number | null;
  error?: string | null;
}

export interface TrajectoryProjectionState {
  run_id: string | null;
  status:
    | "running"
    | "completed"
    | "failed"
    | "cancelled"
    | "superseded"
    | "needs_human"
    | null;
  nodes: Record<string, TrajectoryProjectionNode>;
  /** 最近一次 run/settled 的 payload（附 _seq 锚点）；无结算时为 null */
  settlement: (Record<string, unknown> & { _seq?: number }) | null;
  last_seq: number;
}

export interface HarnessProjectionResponse {
  stream_id: string;
  target: HarnessProjectionTarget;
  last_seq: number;
  schema_version: number;
  /** 通用 envelope：state 形状随 target 不同，具体投影用子接口窄化。 */
  state: unknown;
}

export interface TrajectoryProjectionResponse extends HarnessProjectionResponse {
  state: TrajectoryProjectionState;
}

export interface Skill {
  name: string;
  description: string;
  source: string;
}

export interface SkillDetail extends Skill {
  body: string;
  allowed_tools: string[];
  context: string;
  path: string;
}

export interface MCPServerTool {
  name: string;
  description: string;
}

export interface MCPServer {
  name: string;
  command: string;
  url: string;
  args: string[];
  transport: string;
  enabled: boolean;
  require_approval: boolean;
  env_keys: string[];
  tools: MCPServerTool[];
  error: string;
}

export interface ContextStats {
  conversation_id: string;
  model: string;
  limit: number;
  used: number;
  tokens_in?: number;
  tokens_out?: number;
  cache_read_tokens?: number;
  cost_usd?: number;
  breakdown: Record<string, number>;
  updated_at: string | null;
}

export interface TestRun {
  id: string;
  workspace_id: string;
  language: string;
  kind: "run" | "generated";
  command: string;
  status: "queued" | "running" | "passed" | "failed" | "error" | "timeout";
  exit_code: number | null;
  stdout: string;
  stderr: string;
  duration_ms: number;
  summary: Record<string, number>;
  artifact: {
    target?: string;
    source_file?: string;
    test_path?: string;
    test_code?: string;
    run_target?: string;
    model?: string;
    generation_tokens_in?: number;
    generation_tokens_out?: number;
  };
  created_at: string;
}

export interface ConsoleInfo {
  shell: string;
  version: string;
  cwd: string;
}

export interface ConsoleDone {
  exit_code: number | null;
  cwd: string;
  duration_ms: number;
  timed_out: boolean;
}

export interface Health {
  status: string;
  version: string;
  env: string;
  database: string;
  llm_configured: boolean;
  embedding_provider: string;
  llm_model: string;
  embedding_model: string;
}

export interface AIProviderModel {
  id: string;
  label: string;
}

export interface AIProvider {
  id: string;
  label: string;
  description: string;
  base_url: string;
  docs_url: string;
  requires_key: boolean;
  models: AIProviderModel[];
  default_model: string;
  supports_dimensions: boolean;
  custom: boolean;
  /** 默认线协议（openai | responses | anthropic | gemini | vertex | bedrock | azure）。 */
  protocol?: string;
  /** 分组类别（primary | gateway | global | domestic | local）。 */
  category?: string;
  /** 未填密钥时依次尝试的环境变量名。 */
  env_keys?: string[];
}

export type LLMAuthType = "api_key" | "oauth" | "none";
export type ThinkingLevel =
  | "off"
  | "minimal"
  | "low"
  | "medium"
  | "high"
  | "xhigh"
  | "max";

export interface LLMProfileView {
  id: string;
  name: string;
  provider: string;
  base_url: string;
  model: string;
  models: string[];
  api_key_set: boolean;
  api_key_hint: string | null;
  protocol: string;
  auth_type: LLMAuthType;
  temperature: number;
  max_tokens: number;
  thinking_level?: ThinkingLevel;
  configured: boolean;
  active: boolean;
  context_window?: number;
  is_reasoning?: boolean;
  supported_thinking_levels?: ThinkingLevel[];
  input_modalities?: string[];
  supports_vision?: boolean;
  pricing?: ModelPricing | null;
}

export interface LLMConfigView {
  profile_id?: string;
  profile_name?: string;
  provider: string;
  base_url: string;
  model: string;
  models?: string[];
  api_key_set: boolean;
  api_key_hint: string | null;
  temperature: number;
  max_tokens: number;
  thinking_level?: ThinkingLevel;
  context_window?: number;
  is_reasoning?: boolean;
  supported_thinking_levels?: ThinkingLevel[];
  input_modalities?: string[];
  supports_vision?: boolean;
  pricing?: ModelPricing | null;
  configured: boolean;
  /** wire 协议：openai | responses | anthropic | gemini | vertex | bedrock | azure */
  protocol: string;
  /** 鉴权方式：api_key | oauth | none */
  auth_type?: LLMAuthType;
  /** 按角色覆写的模型路由映射（subagent / compaction / memory_extract） */
  role_models?: Record<string, string>;
  /** 按思考档位覆写的推理 token 预算 */
  thinking_budgets?: Record<string, number>;
}

export interface LLMConfig {
  profile_id?: string;
  profile_name?: string;
  provider: string;
  base_url?: string;
  model?: string;
  models?: string[];
  api_key?: string;
  temperature?: number;
  max_tokens?: number;
  protocol?: string;
  auth_type?: LLMAuthType;
  role_models?: Record<string, string>;
  thinking_level?: ThinkingLevel;
  thinking_budgets?: Record<string, number>;
}

export interface AIConfigUpdate {
  llm?: LLMConfig;
  delete_profile_id?: string;
  embedding?: { provider: string; base_url?: string; model?: string; api_key?: string };
  web_fetch?: {
    url?: string;
    api_key?: string;
  };
}

export interface AITestRequest extends AIConfigUpdate {
  target: "llm" | "embedding" | "web_fetch";
}

export interface EmbeddingConfigView {
  provider: string;
  base_url: string;
  model: string;
  api_key_set: boolean;
  api_key_hint: string | null;
  dim: number;
  configured: boolean;
}

export interface WebFetchConfigView {
  url: string;
  api_key_set: boolean;
  api_key_hint: string | null;
  configured: boolean;
}

export interface ModelSwitchRequest {
  profile_id?: string;
  provider: string;
  model: string;
  thinking_level?: ThinkingLevel;
  activate?: boolean;
}

export interface RegisteredModelView {
  profile_id: string;
  profile_name: string;
  provider: string;
  model_id: string;
  label: string;
  base_url: string;
  protocol: string;
  auth_type: string;
  source: string;
  configured: boolean;
  active: boolean;
  api_key_hint: string | null;
  thinking_level: ThinkingLevel;
  context_window: number;
  max_output_tokens: number;
  is_reasoning: boolean;
  supports_prompt_cache: boolean;
  supported_thinking_levels: ThinkingLevel[];
  input_modalities?: string[];
  supports_vision?: boolean;
  pricing?: ModelPricing | null;
  visible_in_picker?: boolean;
}

export interface RegisteredProviderGroupView {
  profile_id: string;
  name: string;
  provider: string;
  base_url: string;
  protocol: string;
  auth_type: string;
  source: string;
  configured: boolean;
  active: boolean;
  api_key_hint: string | null;
  thinking_level: ThinkingLevel;
  live_synced?: boolean;
  hidden_in_picker?: boolean;
  models: RegisteredModelView[];
}

export interface AIRegistryView {
  active_profile_id: string;
  active_provider: string;
  active_model: string;
  active_thinking_level: ThinkingLevel;
  hidden_picker_models?: string[];
  groups: RegisteredProviderGroupView[];
}

export interface AIConfig {
  llm: LLMConfigView;
  llm_profiles?: LLMProfileView[];
  hidden_picker_models?: string[];
  embedding: EmbeddingConfigView;
  web_fetch?: WebFetchConfigView;
  catalog: { llm: AIProvider[]; embedding: AIProvider[] };
}

export interface AITestResult {
  ok: boolean;
  target: string;
  latency_ms: number;
  model: string;
  detail: string;
  dim?: number | null;
}

export interface BenchmarkRun {  id: string;
  suite: string;
  version: string;
  run_label: string;
  model: string;
  prompt_version: string;
  index_job_id: string | null;
  metrics: Record<string, number | string | null>;
  created_at: string;
}

export interface ImpactNode {
  symbol_id: string;
  name: string;
  qualified_name: string;
  kind: string;
  path: string;
  start_line: number;
  end_line: number;
  depth: number;
  direction: "in" | "out";
  relation_type: string;
  resolution_status: string;
}

export interface ImpactResult {
  root: {
    symbol_id: string;
    name: string;
    qualified_name: string;
    kind: string;
    path: string;
    start_line: number;
    end_line: number;
  };
  depth: number;
  direction: "in" | "out" | "both";
  nodes: ImpactNode[];
  edges: { source: string; target: string; type: string; resolution_status: string; depth: number }[];
  unresolved: { source: string; target_name: string; type: string; resolution_status: string; depth: number }[];
  truncated: boolean;
}

export interface FsRoot {
  path: string;
  label: string;
  source?: "env" | "trusted" | "builtin";
  removable?: boolean;
}

export interface FsEntry {
  name: string;
  path: string;
  is_dir: boolean;
  size_bytes: number;
  language: string | null;
  has_children: boolean;
}

export interface FsList {
  path: string;
  parent: string | null;
  entries: FsEntry[];
  truncated: boolean;
  trusted?: boolean;
  can_browse_all?: boolean;
  is_fs_root?: boolean;
}

export interface Overview {
  workspaces: { total: number; indexed: number };
  runs: { total: number; completed: number; failed: number; waiting: number };
  tests: {
    total: number;
    passed: number;
    failed: number;
    pass_rate: number;
    avg_duration_ms: number;
  };
  languages: Record<string, number>;
  recent_runs: AgentRun[];
}

export type MemoryKind =
  | "preference"
  | "constraint"
  | "decision"
  | "fact"
  | "bugfix"
  | "todo"
  | "episode";

export type MemoryScope = "project" | "global";

export interface MemoryEntry {
  id: string;
  scope: MemoryScope;
  kind: MemoryKind;
  title: string;
  content: string;
  files: string[];
  tags: string[];
  source: string;
  importance: number;
  confidence: number;
  pinned: boolean;
  use_count: number;
  conversation_id: string | null;
  created_at: string;
  last_used_at: string | null;
}

export interface MemoryList {
  items: MemoryEntry[];
  total: number;
  limit: number;
  offset: number;
}

export interface MemorySearchResult {
  items: MemoryEntry[];
  index: string;
}

export interface MemoryDeleteResult {
  archived: boolean;
  deleted: boolean;
}

export interface MemoryReflectResult {
  merged: number;
  superseded: number;
  archived: number;
  promoted: number;
  skipped: boolean;
}

export interface RepoMapCommunity {
  id: number;
  label: string;
  files: number;
  symbols: number;
  examples: string[];
}

export interface RepoMapNode {
  name: string;
  qualified_name: string;
  path: string;
  kind: string;
  line: number;
  degree: number;
}

export interface RepoMapEntry extends RepoMapNode {
  route: string | null;
}

export interface RepoMapCycle {
  files: string[];
}

export interface RepoMap {
  index_job_id: string | null;
  available: boolean;
  communities: RepoMapCommunity[];
  god_nodes: RepoMapNode[];
  entry_points: RepoMapEntry[];
  cycles: RepoMapCycle[];
  stats: Record<string, number>;
}

export type ExtensionUiSlotArea = "status" | "widget" | "footer";
export type ExtensionUiSlotTone = "neutral" | "info" | "success" | "warning" | "danger";

export interface ExtensionUiSlot {
  id: string;
  area: ExtensionUiSlotArea;
  title?: string;
  text?: string;
  tone?: ExtensionUiSlotTone;
  badge?: string;
  progress?: number;
  items?: Array<{ label: string; value: string }>;
}

export interface ExtensionUiSlotEvent {
  action: "upsert" | "clear";
  area: ExtensionUiSlotArea;
  slot_id: string;
  slot?: ExtensionUiSlot;
}

export interface SandboxStatus {
  mode: "subprocess" | "docker" | string;
  full: boolean;
  enforcement: string;
  reason: string;
  warning: string | null;
  can_switch?: boolean;
  docker_available?: boolean;
  docker_reason?: string;
}

export type TraceEntryKind =
  | "system"
  | "user"
  | "context"
  | "compacted"
  | "message"
  | "tool"
  | "subtool";

export interface TraceAttachment {
  id: string;
  name: string;
  mime_type: string;
  size_bytes?: number | null;
}

export interface TraceUsage {
  input_tokens: number;
  output_tokens: number;
  cache_read_tokens: number;
  cache_write_tokens: number;
  reasoning_tokens: number;
  cost_usd: number;
}

export interface TraceToolSchema {
  name: string;
  description: string;
  parameters: Record<string, unknown>;
}

export interface TraceEntry {
  id: string;
  index: number;
  turn: number | null;
  step: number;
  kind: TraceEntryKind;
  status: "completed" | "running" | "error";
  label: string;
  args_preview: string;
  output_preview: string;
  input_detail?: unknown;
  output_detail?: string | null;
  thinking?: string | null;
  tool_name?: string | null;
  tool_call_id?: string | null;
  parent_id?: string | null;
  is_error: boolean;
  started_at_ms?: number | null;
  duration_ms?: number | null;
  ttft_ms?: number | null;
  decoding_ms?: number | null;
  usage?: TraceUsage | null;
  model?: string | null;
  provider?: string | null;
  attachments?: TraceAttachment[];
  request_index?: number | null;
}

export interface ConversationTrace {
  conversation_id: string;
  model?: string | null;
  provider?: string | null;
  entries: TraceEntry[];
  tool_schemas: Record<string, TraceToolSchema>;
}
