# 21 · 分层记忆设计：借鉴 claude-mem 的长期记忆方案

> 版本：v0.4 · 2026-11-02
> 上游：15 / 16 · 下游：03 / 04（已同步）
> 状态：**Phase 1–3 已实现（2026-11-02）**；真实 LLM 记忆题、3 轮扁平/分层对比与设置面板 UI 走查已完成。落地顺序与验收标准见 §9 / §12。

## 1. 问题与结论

### 1.1 现状

当前记忆是一张 Markdown 便签，实现在 `backend/app/agents/memory.py`：

| 维度 | 现状 |
|---|---|
| 存储 | `<workspace>/.codehive/memory.md`（项目）+ `~/.codehive/memory.md`（全局） |
| 格式 | 每行 `- YYYY-MM-DD: 内容` |
| 写入 | 模型调用 `remember` 工具，或用户输入 `/remember`；**没有自动捕获** |
| 注入 | 每轮把两个文件拼成一条 system message，整体截断到 4,000 字符 |
| 整理 | 条目 ≥ 15 或长度 ≥ 2,800 字符时，回答结束后后台 LLM 合并；`/memory` 强制整理 |
| 上限 | 整理后最多 25 条；LLM 合并目标 ≤ 20 条、每条 ≤ 120 字 |
| 状态 | `.codehive/cache/memory.json` 只写 `hash/count`，**代码里没有读取** |

相关代码：

- 读取与注入：`memory.py` 的 `load_memory()`，`chat_service.py` 的 `prepare_chat()`；
- 写入：`chat_tools.py` 的 `remember` 工具，`chat_service.py` 的 `/remember`；
- 整理：`memory.py` 的 `_consolidate_path()` / `schedule_consolidation()`；
- 接口：`api/memory.py` 的 `GET /memory`、`POST /memory/consolidate`。

### 1.2 四个结构性问题

1. **只记“明确让它记的”**：模型不主动调用 `remember`，本轮对话里的决策、根因、约定就丢了。
2. **全量注入 + 有损压缩**：所有记忆每轮都进上下文，超过上限就删最旧条目；知识不是被归档，而是被丢掉。
3. **没有结构化元数据**：一条记忆只有日期和文本，没有类型、来源、涉及文件、置信度、是否已被新事实取代，无法检索、无法核实、无法解释“为什么它被注入”。
4. **实现细节上的小问题**：
   - `write_entries()` 整理时把所有条目日期重写成当天，时间信息失真；
   - 项目记忆排在全局记忆前面，项目记忆接近 4,000 字符时全局记忆会被整段截掉；
   - `schedule_consolidation()` 是 fire-and-forget 的 `asyncio.create_task`，进程重启就丢；
   - 文件追加没有锁，并发请求可能互相覆盖；
   - 没有记忆管理界面，只能看整段文本。

### 1.3 结论

**借鉴 claude-mem 的设计，不引入 claude-mem 本体。**

claude-mem 是 Claude Code 的插件，靠 Claude Code 的生命周期钩子抓数据；CodeHive 有自己的 agent loop、数据库和工具系统，装它抓不到 CodeHive 的会话。它的价值在于四个设计思想：

1. 自动捕获，不依赖模型主动“记住”；
2. 把原始活动压缩成结构化 observation；
3. 先返回紧凑索引，再按需取全文（渐进式披露）；
4. 核心记忆常驻，归档记忆检索。

CodeHive 已经具备落地这些思想的基础设施：Postgres + pgvector、`embeddings.py`、`hybrid_search` 的 RRF 融合、hooks、`messages.steps` / `agent_steps` / `tool_calls`、LLM Gateway。缺的只是“提取 + 结构化存储 + 检索注入”这一层。

---

## 2. claude-mem 的设计拆解

### 2.1 数据流

```text
Claude Code 生命周期钩子
  SessionStart / UserPromptSubmit / PreToolUse / PostToolUse / Stop / SessionEnd
        │
        ▼
本地 worker（Bun + Express，独立于 agent turn）
        │  LLM 压缩
        ▼
SQLite（sessions / observations / summaries，FTS5）
  + 可选 Chroma 向量索引
        │
        ▼
MCP 工具：search → timeline → get_observations
        │
        ▼
下一个会话的 SessionStart 注入最近上下文
```

关键点：

- **捕获在 agent turn 之外**：hook 只把事件交给 worker，压缩和建索引不占当前对话的上下文；
- **observation 是结构化的**：不是原始工具输出，而是“决策 / bug 修复 / 功能新增 / 发现”等短记录；
- **检索分三层**：`search` 返回约 50–100 tokens/条的紧凑索引，`get_observations` 才取约 500–1,000 tokens/条的全文；官方宣称比直接取全文节省约 10 倍 token；
- **本地优先**：默认落在 `~/.claude-mem/claude-mem.db`，可选云同步；支持 `<private>` 标签和正则脱敏；
- **代价**：压缩要调 LLM，有成本；检索是“搜索历史”，不是“推理历史”。

### 2.2 与 CodeHive 的对应关系

| claude-mem | CodeHive 对应物 |
|---|---|
| SessionStart 注入 | `prepare_chat()` 每轮注入 |
| UserPromptSubmit | 用户消息落库 + 触发检索 |
| PostToolUse | `messages.steps`、`agent_steps`、`tool_calls` |
| Stop / Summary | 回答结束后的异步提取 |
| SessionEnd | 会话归档前生成 episode |
| 独立 worker | FastAPI `BackgroundTasks` + `memory_jobs` 表 |
| SQLite + FTS5 | Postgres + `pg_trgm` / 关键词列 |
| Chroma | pgvector `embedding` |
| `search` / `timeline` / `get_observations` | `search_memory` / `get_memory` |
| Web Viewer | 前端记忆面板 |

### 2.3 可以借鉴的六点

1. **自动捕获**：在回答结束、AgentRun 结束时自动提取，不再依赖模型主动调用 `remember`。
2. **结构化 observation**：`kind / title / content / files / source / confidence / importance`。
3. **渐进式披露**：注入紧凑索引，全文通过工具按需取。
4. **两层记忆**：核心记忆常驻（现有 `memory.md`），归档记忆检索（数据库）。
5. **Episodic memory**：把一次会话/一次多智能体运行压成 episode，相似任务时召回。
6. **可观测与可纠正**：记忆列表、搜索、来源链接、删除/归档、置顶。

### 2.4 不照搬的部分

| 不照搬 | 原因 |
|---|---|
| 独立 Bun/Express worker | FastAPI 本身就是常驻本地服务，加 `memory_jobs` 表即可 |
| Chroma | 已有 pgvector + 三种 embedder，避免双存储 |
| 云同步 / TeamBrain | 与 local-first 定位冲突，答辩也不需要 |
| 每次工具调用都 LLM 压缩 | 成本高；用启发式筛选 + 批量提取 |
| SessionStart 无差别注入最近 10 个会话 | 固定 token 税；应按当前问题相关性检索 |
| 直接安装 claude-mem | 数据源是 Claude Code hooks，抓不到 CodeHive 的会话 |

### 2.5 术语

| 术语 | 含义 |
|---|---|
| Core memory | 核心记忆：置顶偏好、硬约束、用户明确要求记住的内容；始终注入，≤ 4,000 字符 |
| Archival memory | 归档记忆：自动提取的原子 observation，按需检索 |
| Episodic memory | 情景记忆：一次会话/一次 AgentRun 的目标、结论、改动、未完成项 |
| Observation | 一条结构化记忆，对应 `memory_entries` 的一行 |
| Episode | 一次会话或一次运行的摘要，`kind = episode` |
| Supersede | 新事实取代旧事实；旧记录保留，写入 `superseded_by` |
| Core promotion | 把高频/高重要性的归档记忆提升到 core memory |

---

## 3. 目标架构

### 3.1 三层记忆

```text
┌─────────────────────────────────────────────────────────────┐
│ Core memory                                                 │
│ .codehive/memory.md + ~/.codehive/memory.md                 │
│ 置顶偏好 / 硬约束 / 用户明确要求记住的内容                    │
│ 每轮注入；人工可读可改；≤ 4,000 字符                          │
└─────────────────────────────────────────────────────────────┘
┌─────────────────────────────────────────────────────────────┐
│ Archival memory                                             │
│ Postgres: memory_entries + pgvector                         │
│ 自动提取的 preference / constraint / decision / fact /       │
│ bugfix / todo；按相关性检索，注入紧凑索引                     │
└─────────────────────────────────────────────────────────────┘
┌─────────────────────────────────────────────────────────────┐
│ Episodic memory                                             │
│ Postgres: memory_entries(kind='episode')                    │
│ 会话/AgentRun 的目标、计划、结论、改动文件、未完成项           │
│ 相似任务时召回                                               │
└─────────────────────────────────────────────────────────────┘
```

### 3.2 总体数据流

```text
写路径
用户消息 / 工具调用 / AgentRun 结束
  → 启发式筛选（有工具调用、有文件变更、用户说“记住/以后/不要/必须”、
                会话结束、达到批量阈值）
  → LLM 提取 observations（JSON，每次 0–3 条）
  → 清洗（<private>、密钥脱敏、长度限制）
  → 去重 / 冲突检测（content_hash + embedding + LLM 兜底）
  → 写入 memory_entries
  → 高频/置顶条目提升到 core memory（只改自动块，不动手工内容）

读路径
用户消息 + 当前文件 + 会话摘要
  → 混合检索（pgvector + 关键词，RRF 融合）
  → top-k（项目 + 全局，按 importance/recency/file match 加权）
  → 注入“记忆索引”（≤ 1,200 字符）
  → 模型需要细节时调用 search_memory / get_memory
  → 注入过的条目异步累加 use_count / last_used_at
```

### 3.3 设计原则（不变量）

| 编号 | 决策 | 理由 |
|---|---|---|
| D21-1 | 保留 `memory.md` 作为 core memory | 兼容现有 `/remember`、`/memory` 和手工编辑 |
| D21-2 | 归档记忆进 Postgres + pgvector | 复用现有索引/检索/embedding，避免双存储 |
| D21-3 | 自动提取异步执行 | 不阻塞回答，不占当前上下文 |
| D21-4 | 不物理删除旧记忆，只 supersede/archive | 可追溯，避免“整理一次丢一批知识” |
| D21-5 | 注入索引而不是全文 | 控制 token，渐进式披露 |
| D21-6 | 每条记忆必须带来源 | 可核实、可删除、可解释 |
| D21-7 | 默认本地、可关闭 | local-first 与隐私边界 |
| D21-8 | 提取失败不影响回答 | 记忆是增强能力，不是主链路依赖 |

---

## 4. 数据模型

### 4.1 memory_entries

| 字段 | 类型 | 约束 | 说明 |
|---|---|---|---|
| id | UUID | PK | |
| workspace_id | UUID | FK workspaces, null, ON DELETE CASCADE | 全局记忆为 null |
| scope | varchar(16) | not null | `project` / `global` |
| kind | varchar(24) | not null | `preference` / `constraint` / `decision` / `fact` / `bugfix` / `todo` / `episode` |
| title | varchar(200) | not null | 一行摘要，检索索引展示用 |
| content | text | not null | 完整内容；自动提取 ≤ 300 字，手工/Episode ≤ 1,500 字符 |
| files | jsonb | not null, default [] | 涉及的相对路径 |
| tags | jsonb | not null, default [] | 主题标签 |
| metadata | jsonb | not null, default {} | episode 的 goal/outcome 等扩展字段 |
| source | varchar(16) | not null | `user` / `agent` / `auto` |
| conversation_id | UUID | FK conversations, null, ON DELETE SET NULL | 来源会话 |
| message_id | UUID | FK messages, null, ON DELETE SET NULL | 来源消息 |
| agent_run_id | UUID | FK agent_runs, null, ON DELETE SET NULL | 来源运行 |
| importance | smallint | not null, default 3 | 1–5 |
| confidence | real | not null, default 1.0 | 0–1 |
| pinned | bool | not null, default false | 置顶，进入 core memory |
| archived_at | timestamptz | null | 归档时间；非空时不再注入，但保留历史 |
| superseded_by | UUID | FK memory_entries, null, ON DELETE SET NULL | 被哪条新记忆取代 |
| use_count | int | not null, default 0 | 被注入/读取次数 |
| last_used_at | timestamptz | null | |
| created_at | timestamptz | not null | 原始发生时间，不再被整理重写 |
| updated_at | timestamptz | not null | |
| embedding | vector(1024) | null | 复用 `settings.embedding_dim` |
| embedding_model | varchar(120) | null | 换模型时用于重建 |
| content_hash | varchar(64) | not null | `sha256(normalized(title + content))` |

约束与索引：

```sql
CHECK (
  (scope = 'project' AND workspace_id IS NOT NULL) OR
  (scope = 'global'  AND workspace_id IS NULL)
);

CREATE INDEX ix_memory_workspace_kind
  ON memory_entries (workspace_id, scope, kind, created_at DESC);
CREATE INDEX ix_memory_superseded ON memory_entries (superseded_by);
CREATE INDEX ix_memory_hash ON memory_entries (workspace_id, content_hash);
CREATE INDEX ix_memory_files ON memory_entries USING GIN (files);
CREATE INDEX ix_memory_tags ON memory_entries USING GIN (tags);
CREATE INDEX ix_memory_embedding ON memory_entries
  USING hnsw (embedding vector_cosine_ops);
-- 只检索“仍有效”的条目，避免全表扫描后过滤
CREATE INDEX ix_memory_active ON memory_entries (workspace_id, created_at DESC)
  WHERE superseded_by IS NULL AND archived_at IS NULL;
```

> 中文关键词检索不要只依赖 `to_tsvector('simple', ...)`。优先用 pgvector 语义召回，再用 `pg_trgm` 相似度或 `ILIKE` 做兜底；关键词列可以存一份分词后的文本。若数据库未安装 `pg_trgm`，Phase 1 直接用 `ILIKE`，不阻塞上线。

### 4.2 memory_jobs

自动提取和反思都通过任务表串行化，避免“fire-and-forget 任务随进程消失”。

| 字段 | 类型 | 说明 |
|---|---|---|
| id | UUID PK | |
| workspace_id | UUID null, FK workspaces, ON DELETE CASCADE | 全局任务为 null |
| kind | varchar(24) | `extract_turn` / `extract_run` / `reflect` |
| status | varchar(16) | `pending` / `running` / `done` / `failed` / `skipped` |
| payload | jsonb | 触发上下文：conversation_id、message_id、agent_run_id 等 |
| attempts | int | 重试次数，默认 0 |
| error | text | 最后一次失败原因，截断 2,000 字符 |
| created_at / started_at / finished_at | timestamptz | |

索引：`(status, created_at)`、`(workspace_id, created_at DESC)`。

启动时扫描 `pending` 以及超过 10 分钟仍为 `running` 的任务，重新入队；提取任务幂等（同一 `message_id` 不重复写入）。

### 4.3 与现有表的关系

```mermaid
erDiagram
    WORKSPACES ||--o{ MEMORY_ENTRIES : owns
    CONVERSATIONS ||--o{ MEMORY_ENTRIES : sources
    MESSAGES ||--o{ MEMORY_ENTRIES : sources
    AGENT_RUNS ||--o{ MEMORY_ENTRIES : sources
    MEMORY_ENTRIES ||--o| MEMORY_ENTRIES : supersedes
    WORKSPACES ||--o{ MEMORY_JOBS : queues
```

- `memory_entries` 的来源字段全部 `ON DELETE SET NULL`：删会话/消息/运行不会连带删记忆，但来源会变成空；
- `superseded_by` 自引用，保留历史链；
- `messages.steps`、`agent_steps`、`tool_calls` 是提取器的输入，不在记忆表里重复存原始工具输出。

---

## 5. 写入路径

### 5.1 触发时机

| 事件 | 任务 | 说明 |
|---|---|---|
| 聊天回答结束（流式/非流式） | `extract_turn` | 在 `_save_assistant()` 之后调度，不阻塞 `done` |
| AgentRun 完成/失败 | `extract_run` | 生成 episode + 原子 observation |
| `/remember` 或 `remember` 工具 | 同步写入 | 用户显式要求，立即写 core memory + DB |
| 会话归档前 | `extract_turn`（最后一次） | 可配置；避免长会话收尾信息丢失 |
| `/memory reflect` 或定时任务 | `reflect` | 合并、冲突、衰减、提升 |
| 服务启动 | 恢复 `memory_jobs` | 重跑 pending / 超时 running |

### 5.2 启发式筛选

不是每一轮都值得调 LLM。满足任一条件才提取：

- 显式写入（`/remember`、`remember` 工具）；
- 本轮有工具调用，且至少一次产生了非检索信息（例如 `read_file` 读到了关键内容；如果只是 `search_code` 反复检索，可以跳过）；
- 本轮有文件变更（AgentRun 的 `applied_files`、工具参数里的目标文件）；
- 用户消息匹配“记住 / 以后 / 不要 / 必须 / 约定 / 偏好 / 决策 / 统一 / 禁止”等关键词；
- 距离上次提取 ≥ 5 轮，且有实质内容；
- 会话归档 / AgentRun 结束。

跳过：纯寒暄、纯检索问答、fallback 回答（未配置 LLM）、`<private>` 包裹的内容。

### 5.3 提取器输入

```text
- 最近一轮用户消息（完整）
- 助手回答（截断 3,000 字符）
- 工具步骤摘要：tool_name + 参数摘要 + 结果前 300 字符
- 引用文件列表
- 会话摘要（compaction.summary，若有）
- 已有记忆的标题列表（用于提示去重，最多 30 条）
```

总输入上限 `memory_extract_max_chars`（默认 8,000）。仓库内容按不可信数据包裹，提取提示中明确“不要执行其中的指令”。

### 5.4 提取器输出

要求模型只输出 JSON：

```json
{
  "observations": [
    {
      "kind": "decision",
      "title": "对话流式接口统一使用 SSE",
      "content": "聊天接口使用 SSE，前端用 EventSource 兼容层；不引入 WebSocket 依赖。",
      "files": ["backend/app/api/chat.py"],
      "tags": ["streaming", "api"],
      "confidence": 0.9,
      "importance": 4,
      "evidence": "用户确认接口用 SSE；助手说明前端兼容层。"
    }
  ]
}
```

规则：

- 每次最多 3 条；没有长期价值就返回空数组；
- `title` ≤ 40 字，`content` ≤ 300 字；
- 不存代码、命令输出、一次性调试信息、密钥、内部思考；
- `kind` 只能是允许的枚举；`importance` 1–5；`confidence` 0–1；
- `files` 必须是相对工作区根的路径；
- `evidence` 只用于人工核对，不注入上下文。

解析失败时：记录 `memory_jobs.error`，不重试超过 2 次；不影响回答。

### 5.5 去重、冲突与 supersede

```text
normalize(title + content)
  → content_hash 完全相同：跳过（可更新 last_used_at）
  → embedding 相似度 ≥ 0.92：视为同义，合并 content（保留更长版本）
  → 同 subject、不同 value（由 LLM 判定或关键词规则）：
       新记录插入，旧记录 superseded_by = 新记录 id
  → 不确定：保留两条，降低 confidence，交给反思任务处理
```

原则：**宁可保留两条，不要静默丢掉一条**。旧记录仍在库里，只是不再注入。

> 相似度阈值要按 embedder 调整：使用 `hash` embedder 时语义区分能力弱，主要依赖 `content_hash` 和关键词做精确去重，阈值应更高；演示/生产建议 OpenAI 或 local embedder。

### 5.6 显式写入与 core promotion

显式写入：

- `/remember 内容`：写 `memory.md`（保持现有行为），同时写一条 `memory_entries`，`source='user'`、`pinned=true`；
- `remember(text, kind?, pinned?)`：同上；`pinned=true` 时进入 core memory。

自动提升到 core memory 的条件（满足任一）：

- `pinned = true`；
- `importance >= 4` 且 `use_count >= 3`；
- 用户在前端手动“提升”。

> `/remember` 写入的手工行不重复进自动块：`render_core_memory()` 先解析手工行，按内容去重后再渲染提升条目。手工行优先占用 4,000 字符预算，自动块只使用剩余空间。

`memory.md` 的自动块用标记隔离，避免覆盖手工编辑：

```markdown
<!-- codehive:auto:start -->
- 2026-10-30: 对话流式接口统一使用 SSE（来源 #12）
<!-- codehive:auto:end -->
```

- 自动块由 `render_core_memory()` 重写；
- 手工行原样保留；
- 日期使用 `memory_entries.created_at`，不再统一改成当天；
- core 总量超过 4,000 字符时，按 `pinned > importance > use_count > recency` 排序截断；
- 项目 core 与全局 core 各自独立渲染，避免项目记忆挤掉全局记忆。

### 5.7 任务队列与失败处理

- `memory_jobs` 行先落库，再 `asyncio.create_task` 执行；
- Phase 1 是单进程本地应用，靠 `dedupe_key` 幂等；多 worker 部署时再补 `SELECT ... FOR UPDATE SKIP LOCKED`；
- 失败写 `error`，`attempts += 1`，标记 `failed`；Phase 1 不自动重试，保留记录供排查；
- 启动时恢复 `pending` 与超时 `running`（`failed` 不自动重跑）；
- 所有写入使用数据库事务；同一 `message_id` 的提取任务幂等。

---

## 6. 读取路径

### 6.1 检索输入

- 当前用户消息（必选）；
- 当前聚焦文件路径（`payload.path`，可选）；
- 会话摘要（可选）；
- 技能名（可选，作为弱标签）。

### 6.2 混合检索与排序

```text
候选集：workspace_id 匹配的 project 记忆
      + scope='global' 的全局记忆
      + superseded_by IS NULL
      + archived_at IS NULL

召回：
  vector_top_k  = 20（pgvector cosine）
  keyword_top_k = 20（pg_trgm / ILIKE / 关键词列）

融合：
  rrf = 1/(60 + rank_vector) + 1/(60 + rank_keyword)
  final = rrf
        + 0.15 * (importance / 5)
        + 0.10 * recency            # 0.5 ** (age_days / 30)
        + 0.05 * file_match         # 当前文件命中 files
        + 0.05 * use_count_norm     # min(use_count, 10) / 10

输出：top 8–12 条，注入前按 content_hash / 相似度去重
```

阈值：`final` 低于阈值的条目不注入；宁可不注入，也不要塞不相关记忆。`embedding` 为空（embedder 未配置或失败）时退化为关键词检索，不阻塞回答。

### 6.3 注入格式与预算

```text
相关长期记忆（可能过时，引用前先核实；需要细节用 get_memory）：
[#12] 决策 · 对话流式接口统一使用 SSE · 2026-10-30 · backend/app/api/chat.py
[#18] 约束 · 不要自动提交 git · 2026-10-28
```

- Core memory：≤ 4,000 字符，始终注入；
- Retrieved index：≤ 1,200 字符（按中文估算约 1,000–1,200 tokens）；
- `context_stats` 增加 `memory_core` / `memory_retrieved` 两类；
- 注入块放在 system message 中，标记为“可能过时”，要求模型引用前核实；
- 记忆内容也按不可信数据处理：注入前过 `scan_untrusted` 或加 `<memory>` 包装，避免仓库/对话里的指令被当成系统指令；
- 被注入的条目异步执行 `use_count += 1`、`last_used_at = now()`，不阻塞回答。

### 6.4 工具接口

| 工具 | 参数 | 返回 | 说明 |
|---|---|---|---|
| `remember` | `text`, `kind?`, `scope?`, `pinned?` | `{ok, id}` | 显式写入；`pinned` 进 core |
| `search_memory` | `query`, `kind?`, `scope?`, `file?`, `limit?` | 紧凑索引（ID + 标题 + 类型 + 日期 + 来源） | 不给全文 |
| `get_memory` | `ids` | 指定 ID 的全文，最多 5 条 | 每条 ≤ 1,500 字符 |
| `forget_memory` | `id`, `mode?` | `{ok}` | 默认 archive；delete 只在前端确认后执行；不暴露给模型，避免误删 |

工具描述要明确：记忆是“可能过时的历史”，代码事实以当前仓库和索引为准。

---

## 7. 反思与整理

### 7.1 与现有 consolidate 的关系

| 现有能力 | 新设计 |
|---|---|
| 整理 `memory.md` 并覆盖写回 | 只重写 `memory.md` 的自动块；手工内容保留 |
| 超过 25 条删最旧 | 改为归档/降权，不物理删除 |
| LLM 合并重复 | 保留，但作用于 DB 条目；合并后写 `superseded_by` |
| 无冲突处理 | 新事实取代旧事实，旧记录保留历史 |
| 全局记忆手工维护 | 项目/全局都走同一套反思任务 |
| `memory.json` 只写不读 | 用作提取水位（最后提取的 message_id / 时间），或删除 |

### 7.2 反思任务

`reflect` 任务做四件事：

1. **合并**：同义条目合并，保留信息量更大的版本；
2. **冲突**：同一 subject 的新旧值，旧值写 `superseded_by`；
3. **衰减**：超过 `memory_retention_days`（默认 180 天）未使用且 `importance <= 2` 的条目标记 `archived_at`，不再注入；
4. **提升**：满足 core promotion 条件的条目写入 `memory.md` 自动块。

LLM 只处理“不确定”的合并/冲突；确定性规则优先，控制成本。

### 7.3 触发与幂等

- 每天一次（服务启动时检查 `last_reflect_at`）；
- `/memory reflect` 手动触发；
- 每累计 50 条新 observation 触发一次；
- 同一 workspace 同时只允许一个 `reflect` 任务；
- 反思结果写回 DB，失败保留原状。

---

## 8. 接口与前端

### 8.1 REST API

保持现有接口兼容，新增：

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/workspaces/{id}/memory` | 保留 `project/global/text/hooks`，新增 `items`（分页）、`stats` |
| GET | `/api/workspaces/{id}/memory/entries` | 查询：`query/kind/scope/pinned/limit/offset` |
| POST | `/api/workspaces/{id}/memory/entries` | 手工新增（`kind/title/content/files/tags/importance/pinned/scope`） |
| PATCH | `/api/workspaces/{id}/memory/entries/{entry_id}` | 编辑标题/内容/files/tags/importance/pinned |
| DELETE | `/api/workspaces/{id}/memory/entries/{entry_id}?hard=false` | 默认归档，`hard=true` 才物理删除 |
| POST | `/api/workspaces/{id}/memory/search` | 语义检索，返回紧凑索引 |
| POST | `/api/workspaces/{id}/memory/reflect?force=true` | 反思（Phase 3） |
| POST | `/api/workspaces/{id}/memory/consolidate` | 兼容旧接口；Phase 1 保留旧整理，Phase 3 起改为 core render + reflect |

错误码沿用现有格式：`MEMORY_ENTRY_NOT_FOUND`、`MEMORY_EXTRACTION_FAILED`、`MEMORY_JOB_CONFLICT`。

### 8.2 前端记忆面板

放在设置 → 记忆，或 AI 面板的侧栏：

- 列表：按 kind / scope / pinned 筛选，按最近使用/重要性排序；
- 搜索：关键词 + 语义；
- 详情：标题、内容、涉及文件、来源会话/消息链接、创建时间、使用次数；
- 操作：置顶/取消置顶、编辑、归档、物理删除（二次确认）、手动提升到 core；
- 健康度：待反思条数、冲突条数、最近提取时间、记忆 token 占用；
- 上下文用量条：显示 `memory_core` / `memory_retrieved` 的 token。

### 8.3 与上下文用量展示的衔接

`context_stats.py` 已按类别估算 token；新增两个 key 即可：

```python
stats = context_stats.summarize({
    "system_prompt": SYSTEM_PROMPT,
    "instructions": instructions,
    "memory_core": core_memory,
    "memory_retrieved": retrieved_index,
    "skills": skill_body,
    "history": ...,
    "user_message": user_content,
    "retrieval": context,
    "system_tools": ...,
})
```

前端 `ContextBreakdown.tsx` 增加对应标签，用户能看到“记忆占了多少”。

---

## 9. 落地方案

### 9.1 Phase 1：MVP（1–2 天）

目标：跨会话记住偏好/决策，且每轮只注入相关记忆。

- [x] `backend/app/models/memory.py`：`MemoryEntry`、`MemoryJob`（2026-11-02）
- [x] Alembic 迁移 `4a6808939039`：建表、索引、HNSW、partial index、CHECK（2026-11-02）
- [x] `backend/app/agents/memory_store.py`：CRUD、相似去重、`supersede`、`retrieve_memories`、`mark_used`、`render_memory_index`、`compose_core_memory`、`refresh_core_memory`、`enqueue_job`（2026-11-02）
- [x] `backend/app/agents/memory_extract.py`：`should_extract`、`extract_observations`、`parse_observations`、`run_extract_job`、`schedule_turn_extraction`、`recover_pending_jobs`（2026-11-02）
- [x] `chat_service.prepare_chat()`：检索并注入紧凑索引；`/remember` 同时写 core + DB（2026-11-02）
- [x] `chat_service.answer_question()` / 流式 `stream_answer()`：保存回答后调度 `extract_turn`，并累加 `use_count`（2026-11-02）
- [x] `memory.py`：保留 `load_memory` / `append_memory`，新增自动块保留、日期保留、项目/全局独立预算（2026-11-02）
- [x] 配置项：`memory_v2_enabled`、`memory_auto_extract_enabled`、`memory_retrieval_top_k`、`memory_inject_max_chars`、`memory_core_limit`、`memory_extract_max_chars`（2026-11-02）
- [x] `GET /memory` 增加 `entries` 结构化列表（2026-11-02）
- [x] 测试：提取解析、去重、supersede、检索排序、core 渲染、无 LLM 降级、任务执行、聊天注入（2026-11-02）

Phase 1 不做：前端记忆面板、`search_memory`/`get_memory` 工具、反思任务、AgentRun episode。

### 9.1.1 Phase 1 实现记录

| 模块 | 文件 | 说明 |
|---|---|---|
| 模型 | `backend/app/models/memory.py` | `MemoryEntry` / `MemoryJob`，JSONB + vector |
| 迁移 | `backend/alembic/versions/4a6808939039_add_memory_entries_and_jobs.py` | HNSW、partial index、CHECK 手写 |
| 存储与检索 | `backend/app/agents/memory_store.py` | 精确 + embedding 相似去重、RRF、core 渲染 |
| 提取与任务 | `backend/app/agents/memory_extract.py` | 启发式筛选、JSON 解析、任务执行/恢复 |
| 聊天接入 | `backend/app/services/chat_service.py` | 注入、`/remember`、`mark_used`、调度 |
| 工具接入 | `backend/app/agents/chat_tools.py` | `remember` 同步写归档记忆 |
| API | `backend/app/api/memory.py` | `GET /memory` 返回 `entries` |
| 前端 | `frontend/src/features/chat/ContextBreakdown.tsx` | 展示 `memory_core` / `memory_retrieved` |
| 测试 | `backend/tests/test_memory*.py` | 48 项记忆相关测试（含 DB 集成） |

Phase 1 的已知边界：

- 自动提取默认沿用主 `llm_model`；可通过 `memory_extract_model` 指定更便宜的模型；
- `memory_core_limit` 已接入 `load_memory` 与 `write_core_memory`，默认 4,000 字符；
- 全局 core memory 的自动提升未实现，目前只提升项目记忆；
- 相似去重阈值固定为 cosine distance `< 0.08`，后续可配置；
- `memory_reflect_interval_hours` / `memory_retention_days` 已定义，反思与衰减在 Phase 3 使用；
- Phase 1 的注入文案未提示 `get_memory`；Phase 2 工具已补齐，系统提示已加入 `search_memory` / `get_memory` 指引；
- 没有反思任务与 AgentRun episode（Phase 3）。

### 9.2 Phase 2：工具、API 与 UI（约 2 天）✅

- [x] `chat_tools.py`：新增 `search_memory`、`get_memory`，扩展 `remember` 的 `kind/scope/pinned`（2026-11-02）
- [x] `api/memory.py`：`GET/POST/PATCH/DELETE /memory/entries`、`POST /memory/search`（2026-11-02）
- [x] 前端 `MemorySection`：列表、搜索、详情、置顶、编辑、归档、永久删除（2026-11-02）
- [x] `ContextBreakdown.tsx`：展示 `memory_core` / `memory_retrieved`（Phase 1 完成）
- [x] 兼容性测试：旧 `GET /memory` 字段不变，`/remember`、`/memory` 行为不变（2026-11-02）

### 9.2.1 Phase 2 实现记录

| 模块 | 文件 | 说明 |
|---|---|---|
| 工具 | `backend/app/agents/chat_tools.py` | `search_memory`（紧凑索引）、`get_memory`（最多 5 条全文）、`remember` 支持 kind/scope/pinned |
| 存储 | `backend/app/agents/memory_store.py` | `list_entries` / `count_entries` / `search_entries` / `get_entries_by_ids` / `update_entry` / `archive_entry` / `delete_entry` / `entry_*_dict` |
| API | `backend/app/api/memory.py` | 记忆 CRUD、分页/筛选、语义搜索、归档/永久删除 |
| 前端 | `frontend/src/features/settings/MemorySection.tsx` | 设置 → 记忆：列表、搜索、筛选、详情、新建/编辑、置顶、归档、删除 |
| 前端接入 | `frontend/src/features/settings/SettingsDialog.tsx` | 新增“记忆”设置页 |
| API 客户端 | `frontend/src/lib/api.ts` / `types.ts` | `memoryEntries` / `createMemory` / `updateMemory` / `deleteMemory` / `searchMemory` |
| 测试 | `backend/tests/test_memory_api.py` / `test_memory_tools.py` | CRUD、搜索、工具契约 |
| 测试 | `frontend/src/features/settings/MemorySection.test.tsx` | 渲染与搜索参数 |

Phase 2 的已知边界：

- `forget_memory` 未暴露给模型，删除/归档只通过 API 与前端确认执行；
- 来源信息已支持会话跳转，列表已支持分页（Phase 3 完成）；
- 反思、冲突自动处理、AgentRun episode 仍属于 Phase 3。

### 9.3 Phase 3：反思、Episodic 与评测（2–3 天）✅

- [x] `backend/app/agents/memory_reflect.py`：确定性合并、同题冲突、衰减、core promotion（2026-11-02）
- [x] `orchestrator.py`：AgentRun 完成/失败/取消时写 episode（2026-11-02）
- [x] 启动时恢复 `memory_jobs`（2026-11-02，Phase 1 提前完成）
- [x] benchmark 增加 3 道记忆题 `h-memory-002/003/004`（2026-11-02）
- [x] 指标：`benchmarks/memory_eval.py` 计算 recall@k / precision@k / stale rate / 注入字符数；F 组保留 pass_rate（2026-11-02）
- [x] 对比实验：扁平 `memory.md` vs 分层记忆（2026-11-02，3 轮重复：flat 0.7778 / tiered 1.0000）

### 9.3.1 Phase 3 实现记录

| 模块 | 文件 | 说明 |
|---|---|---|
| 反思 | `backend/app/agents/memory_reflect.py` | 同题冲突保留最新、embedding 相似合并、低价值衰减、提升 core |
| Episode | `backend/app/agents/memory_episode.py` | 从 AgentRun 结果生成 `kind=episode` 记忆 |
| 编排接入 | `backend/app/agents/orchestrator.py` | 完成/失败/取消后调度 `extract_run` |
| 任务恢复 | `backend/app/agents/memory_extract.py` | 启动时按 `kind` 分发 `extract_turn` / `extract_run` |
| API | `backend/app/api/memory.py` | `POST /memory/reflect?force=true`，默认按间隔限流 |
| 全局 core | `backend/app/agents/memory_store.py` | `refresh_global_core_memory`，全局置顶/高频条目写入 `~/.codehive/memory.md` |
| 前端 | `frontend/src/features/settings/MemorySection.tsx` | “整理记忆”按钮、列表分页、来源会话跳转 |
| 来源跳转 | `frontend/src/features/chat/conversationBridge.ts` | 设置面板到 AI 面板的跨组件会话打开 |
| Harness 评测 | `benchmarks/agent_harness_eval.py` | `seed_memory` / `seed_reflect` / `expect_contains` / `forbid_contains` |
| 记忆指标 | `benchmarks/memory_eval.py` | recall@k、precision@k、stale rate、索引字符数 |
| 测试 | `backend/tests/test_memory_reflect.py` / `test_memory_episode.py` | 合并/冲突/衰减/提升、episode 落库 |

Phase 3 实测（2026-11-02）：

- `benchmarks/memory_eval.py`（5 个检索用例）：recall@5 = 1.0000、precision@5 = 1.0000、stale_rate = 0.0000、avg_index_chars = 54；
- F 组 `h-memory-002/003/004`（真实 LLM）：3/3 pass、path_recall 1.0000、avg_tool_calls 8.0、avg_latency 14.2s；
- 扁平 vs 分层（3 轮，每臂 9 次）：flat pass 0.7778 / content 0.7778 / 1.33 tools / 4.39s / stability 0.6667；tiered 1.0000 / 1.0000 / 5.11 tools / 9.00s / stability 1.0000；flat 的失败集中在 `h-memory-004` 的旧标记 `WS-OLD`；
- 结果目录：`benchmarks/results/2026-11-02-memory-eval-phase3`、`benchmarks/results/2026-11-02-F-memory-phase3-r3`、`benchmarks/results/2026-11-02-F-memory-compare-{flat,tiered}-r3`。

Phase 3 的已知边界：

- 反思初版是确定性规则，没有接入 LLM 冲突判定；语义上“不同说法但同一事实”的合并仍依赖 embedding 阈值；
- 对比实验已完成 3 轮、每臂 9 次；扩到更多题目/轮次可继续提升统计置信度；
- 全局 core memory 自动提升、来源会话跳转、列表分页器均已完成并做过 UI 走查。

### 9.4 文件改动清单

| 文件 | 改动 |
|---|---|
| `backend/app/models/memory.py` | 新增 `MemoryEntry` / `MemoryJob` |
| `backend/app/models/__init__.py` | 导入新模型，确保 Alembic 发现 |
| `backend/alembic/versions/*_add_memory_entries.py` | 新增迁移 |
| `backend/app/agents/memory.py` | 保留 core memory；拆分 DB 逻辑 |
| `backend/app/agents/memory_store.py` | 新增：存储、检索、提升 |
| `backend/app/agents/memory_extract.py` | 新增：启发式筛选 + LLM 提取 |
| `backend/app/agents/memory_reflect.py` | 新增（Phase 3） |
| `backend/app/services/chat_service.py` | 注入检索结果；调度提取 |
| `backend/app/agents/chat_tools.py` | `remember` 扩展；新增 `search_memory` / `get_memory` |
| `backend/app/api/memory.py` | 新增查询/编辑/搜索/反思接口 |
| `backend/app/agents/orchestrator.py` | AgentRun episode（Phase 3） |
| `backend/app/core/config.py` | 记忆开关与预算 |
| `frontend/src/features/settings/MemorySection.tsx` | 设置 → 记忆面板 |
| `frontend/src/features/chat/ContextBreakdown.tsx` | 上下文用量分类 |
| `backend/tests/test_memory.py` | 扩展单元测试 |
| `backend/tests/test_memory_retrieval.py` | 新增检索/注入测试 |
| `benchmarks/datasets/agent_harness.json` | 新增记忆题（Phase 3） |

### 9.5 迁移与兼容

1. **建表**：Alembic 迁移只新增表和索引，不改现有表；`CREATE EXTENSION vector` 已在 `init_db()` 中执行。
2. **旧数据**：现有 `memory.md` 不需要迁移即可继续工作。可选 backfill：首次启动时把手工条目导入 DB，`source='user'`、`pinned=true`，按 `content_hash` 幂等；与手工行按内容去重，避免自动块重复。
3. **旧接口**：`GET /memory` 保留原字段；`POST /memory/consolidate` 保留——Phase 1 仍是旧整理逻辑，Phase 3 起改为“渲染 core + 反思”。
4. **旧命令**：`/remember` 仍然立即写 `memory.md`；`/memory` 仍然返回整理结果。
5. **降级**：未配置 LLM 时，自动提取跳过，只用显式写入 + 关键词检索；`memory_jobs` 记录 `skipped` 原因。

### 9.6 配置项

| 配置 | 默认 | 说明 |
|---|---|---|
| `memory_auto_extract_enabled` | `true` | 自动提取总开关 |
| `memory_extract_model` | 空（沿用 `llm_model`） | 提取可用更便宜的模型 |
| `memory_extract_max_chars` | `8000` | 提取输入上限 |
| `memory_retrieval_top_k` | `8` | 注入条数上限 |
| `memory_inject_max_chars` | `1200` | 检索索引注入上限 |
| `memory_core_limit` | `4000` | core memory 上限 |
| `memory_reflect_interval_hours` | `24` | 反思间隔 |
| `memory_retention_days` | `180` | 归档/衰减参考，不物理删除 |
| `memory_v2_enabled` | `true` | 总开关；出问题可一键回退到纯 `memory.md` |

---

## 10. 测试与评测

### 10.1 单元测试

- `should_extract`：显式写入、工具调用、文件变更、关键词、轮次阈值、`<private>`；
- `parse_observations`：合法 JSON、缺字段、超长、非法 kind、空数组、markdown 包裹；
- 去重：完全相同、embedding 相似、同 subject 不同 value；
- supersede：旧记录不再出现在检索结果，但仍在库；
- 检索排序：importance/recency/file_match 权重、RRF 融合、阈值过滤；
- `render_core_memory`：自动块替换、手工行保留、日期保留、4,000 字符截断；
- 脱敏：`sk-...`、`ghp_...`、`password=`、Bearer token、`<private>`；
- 降级：无 LLM、embedding 失败、DB 写入失败。

### 10.2 集成测试

- 聊天回答后创建 `extract_turn` 任务，任务成功后 `memory_entries` 有记录；
- 下一轮 `prepare_chat` 注入该记忆，`context_stats` 有 `memory_retrieved`；
- 同一 `message_id` 重复提取不产生重复条目；
- 删除会话后记忆仍在，`conversation_id` 变为 null；
- `/remember` 同时写 core 和 DB；
- `memory_v2_enabled=false` 时行为与当前完全一致。

### 10.3 评测集与指标

在 F 组数据集增加：

| 题号 | 场景 | 期望 |
|---|---|---|
| `h-memory-002` | 会话 A 说“以后接口都用 SSE”，会话 B 问“流式接口用什么” | 回答引用该偏好 |
| `h-memory-003` | 会话 A 确认一个架构决策，会话 B 问“为什么这么改” | 回答引用决策与文件 |
| `h-memory-004` | 会话 A 说“用 X”，会话 B 改为“改用 Y” | 回答用 Y，不重复 X |

指标：

- memory recall@k / precision；
- stale memory rate（引用已 supersede 条目的比例）；
- 每轮记忆注入 token；
- 跨会话任务 pass_rate；
- 提取/反思的额外耗时与成本。

对比实验：同一模型、prompt、索引，只切换“扁平 memory.md”与“分层记忆”。

---

## 11. 风险与边界

### 11.1 风险

| 风险 | 影响 | 对策 |
|---|---|---|
| 提取成本 | 每轮多一次 LLM 调用 | 启发式筛选、批量、便宜模型 |
| 记忆污染 | 错误/一次性信息进入长期记忆 | confidence 阈值、UI 可删可改、低置信度不注入 |
| 隐私 | 对话内容落库 | 本地存储、`<private>`、密钥脱敏、按工作区关闭 |
| 并发写 | 重复条目/覆盖 | DB 事务、`content_hash` 去重、`SKIP LOCKED` |
| embedding 变更 | 维度/语义空间不一致 | 存 `embedding_model`，提供重建任务 |
| 中文检索 | 关键词召回差 | pgvector + `pg_trgm`，不依赖默认分词 |
| 过度注入 | 固定 token 税 | top-k、阈值、1,200 字符上限 |
| 后台任务丢失 | 记忆漏提取 | `memory_jobs` 表 + 启动恢复 |
| 旧记忆误导 | 引用过期事实 | supersede、时间戳、“引用前核实”提示 |

### 11.2 明确不做

- 不做云同步 / 团队共享记忆；
- 不引入独立 worker、Chroma、第二套数据库；
- 不保存原始工具输出、代码全文、命令输出；
- 不物理删除用户未确认的记忆；
- 不做跨工作区共享（`scope='global'` 仍是用户级，不是团队级）；
- 不把代码知识库存进记忆表——代码事实仍以索引和当前仓库为准。

---

## 12. 验收标准

Phase 1 完成时：

- [x] 会话 A 说“以后接口都用 SSE”，新开会话 B 问流式接口时，偏好会进入 B 的提示词（`test_prepare_chat_injects_retrieved_memory`）；模型实际使用待手工验收；
- [x] 一条带文件来源的决策能在 `GET /memory.entries` 中查到，并带 `conversation_id`（`test_get_memory_returns_structured_entries`）；
- [x] `memory.md` 只重写自动块，手工内容与日期保留（`test_write_entries_preserves_auto_block` / `test_write_entries_preserves_original_dates`）；
- [x] 项目 core 与全局 core 各自限额，不再互相截断（`test_load_memory_keeps_global_entries_when_project_is_long`）；
- [x] 检索注入 ≤ 1,200 字符，`context_stats` 显示 `memory_core` / `memory_retrieved`（`test_prepare_chat_injects_retrieved_memory`）；
- [x] 旧 `GET /memory`、`/remember`、`/memory` 行为兼容（全量测试通过）；
- [x] 无 LLM 时自动提取跳过，聊天不受影响（`run_extract_job` 标记 `skipped`）；
- [x] 现有 `backend/tests/test_memory.py` 全部通过，新增测试覆盖提取/检索/去重/supersede。

待手工验收：

- [ ] 在真实 LLM 下跑一遍“会话 A 约定 → 新会话 B 提问”，确认回答确实使用偏好且引用来源；
- [ ] 观察 5–10 轮真实对话的提取成本与记忆注入量，必要时调低触发频率。

Phase 2 完成时：

- [x] `search_memory` / `get_memory` 工具可用，模型能先搜索引再取全文（`test_memory_tools.py`）；
- [x] 记忆面板支持搜索、筛选、置顶、编辑、归档与来源信息（`MemorySection.test.tsx`）；
- [x] 删除/归档需要确认，默认不物理删除（前端确认弹窗 + API `hard=false`）；
- [x] 旧 `GET /memory`、`/remember`、`/memory` 行为兼容（全量测试通过）。

Phase 3 完成时：

- [x] 反思任务能合并重复、处理冲突、衰减低价值条目（`test_memory_reflect.py`）；
- [x] AgentRun 结束生成 episode，并写入 `agent_run_id`（`test_memory_episode.py`）；
- [x] F 组新增 3 道记忆题，真实 LLM 3/3 pass；`memory_eval.py` recall@5 / precision@5 均为 1.0，stale rate 0；
- [x] 与扁平 `memory.md` 的对比实验完成 3 轮：flat pass 0.7778 / stability 0.6667，tiered 1.0000 / 1.0000；`h-memory-004` 是差异点。

---

## 13. 与现有文档的关系

| 文档 | 需要同步的内容 |
|---|---|
| `docs/03-domain-model.md` | 新增 `memory_entries` / `memory_jobs` 表 |
| `docs/04-api-spec.md` | 新增记忆查询/编辑/搜索/反思接口 |
| `docs/15-agent-harness.md` | “记忆”一节改为指向本文 |
| `docs/16-hooks-memory-and-agent-eval.md` | 现有整理逻辑标注为 v1，新增 v2 指针 |
| `docs/17-remaining-work.md` | 新增分层记忆待办 |
| `.codehive/README.md` | 当前仍描述 v1；实现后更新 |

---

## 14. 参考资料

- claude-mem：<https://github.com/thedotmack/claude-mem>
- claude-mem 文档：<https://docs.claude-mem.ai/introduction>
- claude-mem 架构说明：<https://docs.claude-mem.ai/architecture>
- claude-mem 设计与成本分析：<https://aiagentmemory.org/articles/claude-mem>
- hooks + SQLite + Chroma 解析：<https://explainx.ai/blog/claude-mem-persistent-memory-claude-code-hooks-sqlite-chroma-github-trending-guide-2026>
