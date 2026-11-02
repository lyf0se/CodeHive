# 03 领域模型与数据库设计

> 版本：v0.1 · 2026-10-28
> 上游：01 / 02 · 下游：04 / 05 / 06

## 1. 设计原则

1. **工作区是根**：所有数据都归属一个 `workspace`。
2. **索引是快照**：文件、符号、chunk、关系都绑定 `index_job_id`，查询只读活动快照。
3. **原始文件不重复存储**：代码内容从文件系统读取；DB 存元数据、chunk 文本和向量。
4. **状态显式化**：所有异步任务都有状态枚举，禁止用 null / 字符串猜。
5. **可追溯**：Agent 的每一步、每个工具调用、每次测试都有记录。

## 2. ER 图

```mermaid
erDiagram
    WORKSPACES ||--o{ INDEX_JOBS : has
    WORKSPACES ||--o{ CONVERSATIONS : has
    WORKSPACES ||--o{ AGENT_RUNS : has
    WORKSPACES ||--o{ TEST_RUNS : has
    INDEX_JOBS ||--o{ FILES : contains
    INDEX_JOBS ||--o{ SYMBOLS : contains
    INDEX_JOBS ||--o{ CHUNKS : contains
    INDEX_JOBS ||--o{ RELATIONS : contains
    FILES ||--o{ SYMBOLS : defines
    FILES ||--o{ CHUNKS : contains
    SYMBOLS ||--o{ CHUNKS : spans
    SYMBOLS ||--o{ RELATIONS : source
    CONVERSATIONS ||--o{ MESSAGES : has
    AGENT_RUNS ||--o{ AGENT_STEPS : has
    AGENT_STEPS ||--o{ TOOL_CALLS : has
    AGENT_RUNS ||--o{ TEST_RUNS : triggers
```

## 3. 枚举

```text
WorkspaceSource   local | git | zip
WorkspaceStatus   cloning | ready | error
IndexStatus       pending | running | completed | failed | cancelled
SymbolKind        module | package | class | interface | enum |
                  function | method | constructor | field
RelationType      calls | imports | extends | implements | overrides
ResolutionStatus  resolved | ambiguous | unresolved
RunStatus         pending | running | waiting_approval | completed | failed | cancelled
StepStatus        pending | running | completed | failed | skipped
MessageRole       user | assistant | system
TestStatus        passed | failed | error | timeout
ApprovalGate      plan | diff
ApprovalDecision  approved | rejected
```

## 4. 表结构

### 4.1 workspaces

| 字段 | 类型 | 约束 | 说明 |
|---|---|---|---|
| id | UUID | PK | |
| name | varchar(120) | not null | 展示名 |
| root_path | text | unique, not null | 绝对路径，规范化后 |
| source_type | enum | not null | local / git / zip |
| git_url | text | null | 仅 git |
| git_branch | varchar(255) | null | 仅 git |
| status | enum | not null, default ready | cloning / ready / error |
| primary_language | varchar(32) | null | python / java |
| languages | jsonb | not null, default [] | 探测到的语言列表 |
| active_index_job_id | UUID | null, FK index_jobs | 当前活动快照 |
| error_message | text | null | 克隆 / 探测失败原因 |
| created_at | timestamptz | not null | |
| updated_at | timestamptz | not null | |
| last_opened_at | timestamptz | null | |

索引：`unique(root_path)`、`(status)`。

### 4.2 index_jobs

| 字段 | 类型 | 约束 | 说明 |
|---|---|---|---|
| id | UUID | PK | |
| workspace_id | UUID | FK workspaces, not null | |
| status | enum | not null, default pending | |
| commit_sha | varchar(64) | null | 索引时的 commit |
| file_count | int | not null, default 0 | 扫描文件数 |
| indexed_file_count | int | not null, default 0 | 实际索引数 |
| symbol_count | int | not null, default 0 | |
| chunk_count | int | not null, default 0 | |
| relation_count | int | not null, default 0 | |
| resolved_count | int | not null, default 0 | |
| ambiguous_count | int | not null, default 0 | |
| unresolved_count | int | not null, default 0 | |
| error_message | text | null | |
| stats | jsonb | not null, default {} | 语言分布、跳过原因 |
| started_at | timestamptz | null | |
| finished_at | timestamptz | null | |
| created_at | timestamptz | not null | |

索引：`(workspace_id, created_at desc)`、`(status)`。

### 4.3 files

| 字段 | 类型 | 约束 | 说明 |
|---|---|---|---|
| id | UUID | PK | |
| index_job_id | UUID | FK index_jobs, not null | |
| workspace_id | UUID | FK workspaces, not null | |
| path | text | not null | 工作区相对路径，`/` 分隔 |
| language | varchar(32) | null | python / java / null |
| size_bytes | bigint | not null | |
| line_count | int | not null, default 0 | |
| content_hash | varchar(64) | null | sha256 |
| is_binary | bool | not null, default false | |
| indexed | bool | not null, default false | 是否进入符号 / chunk |
| skip_reason | varchar(64) | null | binary / too_large / ignored / unsupported |

索引：`unique(index_job_id, path)`、`(workspace_id, path)`。

### 4.4 symbols

| 字段 | 类型 | 约束 | 说明 |
|---|---|---|---|
| id | UUID | PK | |
| index_job_id | UUID | FK, not null | |
| file_id | UUID | FK files, not null | |
| parent_symbol_id | UUID | FK symbols, null | 类包含方法 |
| name | varchar(255) | not null | 短名 |
| qualified_name | text | not null | 全限定名 |
| kind | enum | not null | |
| language | varchar(32) | not null | |
| start_line | int | not null | 1-based |
| end_line | int | not null | 1-based |
| signature | text | null | 签名 |
| docstring | text | null | 文档 |
| metadata | jsonb | not null, default {} | 注解、修饰符等 |

索引：`(index_job_id, name)`、`(index_job_id, qualified_name)`、`(file_id)`、`(parent_symbol_id)`。

### 4.5 chunks

| 字段 | 类型 | 约束 | 说明 |
|---|---|---|---|
| id | UUID | PK | |
| index_job_id | UUID | FK, not null | |
| file_id | UUID | FK files, not null | |
| symbol_id | UUID | FK symbols, null | 模块级代码可为空 |
| content | text | not null | 带上下文头的代码 |
| start_line | int | not null | |
| end_line | int | not null | |
| token_count | int | not null | 估算 |
| content_hash | varchar(64) | not null | 去重 |
| embedding | vector(1024) | null | hash / bge-m3 |
| metadata | jsonb | not null, default {} | |

索引：`(index_job_id)`、`(file_id)`、`(symbol_id)`、`(content_hash)`；
向量索引：`HNSW (embedding vector_cosine_ops)`。

### 4.6 relations

| 字段 | 类型 | 约束 | 说明 |
|---|---|---|---|
| id | UUID | PK | |
| index_job_id | UUID | FK, not null | |
| source_symbol_id | UUID | FK symbols, not null | caller / 子类 |
| target_symbol_id | UUID | FK symbols, null | 解析成功时填 |
| target_name | text | not null | 原始目标名 |
| type | enum | not null | calls / imports / extends / implements / overrides |
| resolution_status | enum | not null | |
| source_file_id | UUID | FK files, not null | |
| metadata | jsonb | not null, default {} | 候选列表、表达式 |

索引：`(index_job_id, source_symbol_id)`、`(index_job_id, target_symbol_id)`、`(type)`、`(resolution_status)`。

### 4.7 file_imports

| 字段 | 类型 | 说明 |
|---|---|---|
| id | UUID PK | |
| index_job_id | UUID FK | |
| file_id | UUID FK | |
| imported_name | text | `from x import y` / `import a.b.C` |
| target_file_id | UUID FK null | 解析到的文件 |
| resolution_status | enum | |

### 4.8 conversations / messages

`conversations`：id、workspace_id、title、created_at、updated_at。

`messages`：id、conversation_id、role、content、citations jsonb、agent_run_id null、created_at。

citations 结构：

```json
[
  {
    "file_path": "app/auth/service.py",
    "start_line": 42,
    "end_line": 78,
    "symbol": "AuthService.login",
    "chunk_id": "...",
    "supported": true
  }
]
```

### 4.9 agent_runs / agent_steps / tool_calls

`agent_runs`：id、workspace_id、conversation_id null、task_type、status、goal、plan jsonb、blackboard jsonb、result jsonb、budget jsonb、created_at、started_at、finished_at。

`agent_steps`：id、run_id、agent、step_index、status、input_summary、output jsonb、tokens_in、tokens_out、cost_usd、started_at、finished_at。

`tool_calls`：id、step_id、tool_name、arguments jsonb、result jsonb、status、duration_ms、created_at。

### 4.10 test_runs

id、workspace_id、agent_run_id null、language、command、status、exit_code、stdout、stderr、duration_ms、created_at。

stdout / stderr 截断到 64KB。

### 4.11 benchmark_runs

id、suite（A/B/C/D/E）、version、model、prompt_version、index_job_id、metrics jsonb、created_at。

### 4.12 embedding_cache

| 字段 | 类型 | 说明 |
|---|---|---|
| content_hash | varchar(64) | PK 的一部分 |
| model | varchar(120) | PK 的一部分 |
| dimension | int | |
| embedding | vector(1024) | |
| created_at | timestamptz | |

用于跨索引代复用未变更 chunk 的向量。

## 5. 快照语义

```text
索引开始
→ 新建 index_job(status=running)
→ 所有 files/symbols/chunks/relations 写入该 job
→ 校验 file_count / symbol_count
→ 事务内更新 workspaces.active_index_job_id = job.id
→ job.status = completed
→ 异步清理旧活动代（保留最近 1 代）
```

规则：

1. 查询必须带 `index_job_id = workspace.active_index_job_id`。
2. 索引失败时**不切换**活动代，旧快照继续可用。
3. 同一工作区同时只允许一个 running 索引任务（409）。
4. 删除工作区时级联删除所有索引代。
5. 不承诺历史回滚；旧代清理是后台任务。

## 6. 常用查询

### 6.1 向量召回

```sql
SELECT c.id, c.file_id, c.symbol_id, c.content,
       1 - (c.embedding <=> :query_vec) AS score
FROM chunks c
WHERE c.index_job_id = :active_job_id
ORDER BY c.embedding <=> :query_vec
LIMIT 50;
```

### 6.2 符号查找

```sql
SELECT s.*, f.path
FROM symbols s
JOIN files f ON f.id = s.file_id
WHERE s.index_job_id = :active_job_id
  AND (s.name ILIKE :q OR s.qualified_name ILIKE :q)
ORDER BY s.start_line
LIMIT 50;
```

### 6.3 反向影响（递归 CTE）

```sql
WITH RECURSIVE impacted(symbol_id, depth, path) AS (
  SELECT :seed_symbol_id, 0, ARRAY[:seed_symbol_id]
  UNION ALL
  SELECT r.source_symbol_id, i.depth + 1, i.path || r.source_symbol_id
  FROM relations r
  JOIN impacted i ON r.target_symbol_id = i.symbol_id
  WHERE r.index_job_id = :active_job_id
    AND r.type = 'calls'
    AND i.depth < 2
    AND NOT r.source_symbol_id = ANY(i.path)
)
SELECT * FROM impacted;
```

## 7. 数据保留

| 数据 | 保留策略 |
|---|---|
| 工作区 | 用户删除前保留 |
| 索引代 | 保留活动代 + 最近 1 个成功代；失败代 7 天后清理 |
| 会话 / 消息 | 用户删除前保留 |
| AgentRun / Trace | 180 天或手动清理 |
| TestRun | 90 天 |
| BenchmarkRun | 永久（论文证据） |

## 8. 迁移策略

- 启动时自动执行 `alembic upgrade head`：空库建全套，已有库按版本号升级；
  没有版本号的老库会先 stamp 基线再补迁移（见 `app/core/migrations.py`）。
- 手动迁移：`uv run alembic revision --autogenerate -m "..."`。
- 每个迁移必须可回滚；涉及枚举变更时先加值再删旧值。
