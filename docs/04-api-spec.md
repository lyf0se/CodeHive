# 04 API 规格

> 版本：v0.1 · 2026-10-28
> 上游：01 / 03 · 下游：08

## 1. 约定

- Base URL：`http://127.0.0.1:8000/api`
- 前端开发地址：`http://localhost:5173`，Vite 将 `/api` 代理到后端。
- 内容类型：`application/json`，上传除外。
- 时间：ISO 8601，UTC。
- ID：UUID 字符串。
- 分页：`limit`（默认 50，最大 200）、`offset`（默认 0）。
- 每个响应带 `X-Request-ID`（请求头透传或自动生成），后端日志按它关联一次请求。
- 鉴权：默认无登录（local 模式）。设置 `API_TOKEN` 后，除 `/api/health`、文档与 OPTIONS 外，
  所有请求需带 `Authorization: Bearer <token>` 或 `X-API-Token: <token>`；前端把令牌存在浏览器本地。
- 错误格式：

```json
{
  "error": {
    "code": "WORKSPACE_PATH_OUTSIDE_ROOTS",
    "message": "路径不在允许的工作区根目录内",
    "details": { "path": "D:/Windows" }
  }
}
```

- 成功响应不包 `data` 外层，直接返回资源。

## 2. 健康检查

### GET /api/health

```json
{
  "status": "ok",
  "version": "0.1.0",
  "env": "dev",
  "database": "up",
  "llm_configured": true,
  "embedding_provider": "qwen",
  "llm_model": "qwen3.7-plus",
  "embedding_model": "qwen3.7-text-embedding"
}
```

`database` 取值：`up` / `down`。`status` 在数据库异常时为 `degraded`。

## 3. 文件系统浏览

### GET /api/fs/roots

返回允许浏览的根目录。

```json
[
  { "name": "Code", "path": "D:/Code" },
  { "name": "Projects", "path": "D:/Projects" }
]
```

### GET /api/fs/list?path=D:/Code

只列目录，供工作区选择器使用。`path` 为空时返回 roots。

```json
{
  "path": "D:/Code",
  "parent": "D:/",
  "entries": [
    {
      "name": "shop-service",
      "path": "D:/Code/shop-service",
      "type": "directory",
      "is_git": true,
      "has_pyproject": false,
      "has_pom": true,
      "has_gradle": false,
      "is_workspace": false
    }
  ],
  "truncated": false
}
```

错误：

- `403 FS_PATH_OUTSIDE_ROOTS`
- `404 FS_PATH_NOT_FOUND`
- `400 FS_NOT_A_DIRECTORY`

## 4. 工作区

### GET /api/workspaces

```json
[
  {
    "id": "6f1c...",
    "name": "shop-service",
    "root_path": "D:/Code/shop-service",
    "source_type": "local",
    "git_url": null,
    "git_branch": "main",
    "status": "ready",
    "primary_language": "java",
    "languages": ["java"],
    "active_index_job_id": "a1b2...",
    "indexed": true,
    "file_count": 386,
    "symbol_count": 2140,
    "last_opened_at": "2026-10-28T08:00:00Z"
  }
]
```

### POST /api/workspaces/local

注册本地目录，不复制文件。

```json
{ "path": "D:/Code/shop-service", "name": "shop-service" }
```

响应 `201`，返回工作区对象。

错误：

- `403 WORKSPACE_PATH_OUTSIDE_ROOTS`
- `409 WORKSPACE_ALREADY_EXISTS`
- `400 WORKSPACE_NOT_A_DIRECTORY`

### POST /api/workspaces/clone

克隆公开 Git 仓库。异步执行，立即返回 `202`。

```json
{ "git_url": "https://github.com/owner/repo.git", "branch": "main", "name": "repo" }
```

```json
{
  "id": "6f1c...",
  "status": "cloning",
  "source_type": "git",
  "git_url": "https://github.com/owner/repo.git",
  "root_path": "D:/CodeHiveWorkspaces/clones/owner-repo-6f1c"
}
```

错误：

- `400 GIT_URL_INVALID`（非 https、带凭据、内网/localhost）
- `409 WORKSPACE_ALREADY_EXISTS`

### GET /api/workspaces/{workspace_id}

返回工作区详情，含索引统计和语言分布。

### DELETE /api/workspaces/{workspace_id}

解除注册，**不删除磁盘文件**，级联删除 DB 记录。响应 `204`。

### POST /api/workspaces/{workspace_id}/open

更新 `last_opened_at`，用于最近打开排序。

### GET /api/workspaces/{workspace_id}/git

只读的 git 状态；非 git 工作区返回 `available=false`：

```json
{
  "available": true,
  "branch": "main",
  "changes": [{ "status": "M", "path": "src/app.py", "old_path": "" }],
  "commits": [{ "sha": "04fc25d5", "subject": "..." }],
  "error": ""
}
```

`status` 是 `git status --porcelain` 的短码：`M` 已修改、`A` 新增、`D` 删除、
`R` 重命名、`??` 未跟踪；暂存与工作区同时有改动时会出现 `MM` 这类两字母组合。

### GET /api/workspaces/{workspace_id}/git/diff?path=

返回单个文件在 `HEAD` 与工作区之间的内容，供前端并排 diff：

```json
{
  "available": true,
  "path": "src/app.py",
  "old_path": "",
  "status": "M",
  "original": "...",
  "modified": "...",
  "binary": false,
  "truncated": false,
  "error": ""
}
```

- 未跟踪文件 `original` 为空；删除的文件 `modified` 为空；重命名用 `old_path` 取原始内容。
- 二进制文件只返回 `binary=true`，不返回正文；单侧超过 1 MB 会截断并标记 `truncated`。
- `path` 必须是工作区内的相对路径，越界返回 400。

## 5. 索引

### POST /api/workspaces/{workspace_id}/index

启动索引。已有 running 任务时返回 `409 INDEX_ALREADY_RUNNING`。

```json
{
  "id": "job-uuid",
  "workspace_id": "ws-uuid",
  "status": "pending",
  "file_count": 0,
  "symbol_count": 0,
  "chunk_count": 0,
  "relation_count": 0,
  "created_at": "2026-10-28T08:00:00Z"
}
```

### GET /api/workspaces/{workspace_id}/index/jobs?limit=10

返回最近索引任务列表。

### GET /api/index/jobs/{job_id}

```json
{
  "id": "job-uuid",
  "status": "completed",
  "commit_sha": "abc123",
  "file_count": 386,
  "indexed_file_count": 371,
  "symbol_count": 2140,
  "chunk_count": 4032,
  "relation_count": 5680,
  "resolved_count": 4210,
  "ambiguous_count": 410,
  "unresolved_count": 1060,
  "error_message": null,
  "started_at": "...",
  "finished_at": "...",
  "stats": {
    "languages": { "java": 371 },
    "skipped": { "binary": 3, "too_large": 2, "ignored": 10 }
  }
}
```

### GET /api/workspaces/{workspace_id}/index/stats

当前活动快照的统计，供 Code Explorer 和 Metrics 使用。

```json
{
  "index_job_id": "...",
  "files": 386,
  "indexed_files": 371,
  "symbols": 2140,
  "chunks": 4032,
  "relations": 5680,
  "resolution": { "resolved": 4210, "ambiguous": 410, "unresolved": 1060 },
  "languages": { "java": 371 }
}
```

## 6. 文件与符号

### GET /api/workspaces/{workspace_id}/tree?path=

读取文件系统实时目录树，并合并活动索引的文件状态。

```json
{
  "path": "src/main/java",
  "entries": [
    {
      "name": "App.java",
      "path": "src/main/java/App.java",
      "type": "file",
      "language": "java",
      "size_bytes": 1204,
      "indexed": true,
      "skip_reason": null
    },
    {
      "name": "node_modules",
      "path": "node_modules",
      "type": "directory",
      "ignored": true
    }
  ]
}
```

### GET /api/workspaces/{workspace_id}/file?path=src/main/java/App.java

```json
{
  "path": "src/main/java/App.java",
  "language": "java",
  "content": "package com.example;\n...",
  "line_count": 42,
  "size_bytes": 1204,
  "truncated": false,
  "symbols": [
    { "id": "...", "name": "App", "kind": "class", "start_line": 3, "end_line": 42 }
  ]
}
```

限制：单文件最大 1MB；超出返回 `413 FILE_TOO_LARGE`。二进制返回 `415 FILE_BINARY`。

### PUT /api/workspaces/{workspace_id}/file?path=

保存编辑器内容（UTF-8 文本）：

```json
{ "content": "完整的文件内容" }
```

后端复用读取时的路径守卫：拒绝越界路径、`.git`、`.env*`、二进制文件与超过 40 万字符的内容；
返回保存后的 `FileContent`。

### GET /api/workspaces/{workspace_id}/symbols?q=&kind=&language=&limit=

```json
[
  {
    "id": "...",
    "name": "login",
    "qualified_name": "com.example.AuthService.login",
    "kind": "method",
    "file_path": "src/main/java/com/example/AuthService.java",
    "start_line": 42,
    "end_line": 78,
    "signature": "public LoginResult login(LoginRequest req)"
  }
]
```

### GET /api/workspaces/{workspace_id}/symbols/{symbol_id}/references

返回该符号的引用和依赖。

```json
{
  "symbol": { "id": "...", "qualified_name": "..." },
  "callers": [
    { "symbol_id": "...", "file_path": "...", "start_line": 12, "resolution_status": "resolved" }
  ],
  "callees": [],
  "coverage_note": "CALLS 基于静态名称解析，接口实现和反射可能未覆盖"
}
```

## 7. 问答

### POST /api/workspaces/{workspace_id}/chat

```json
{
  "conversation_id": null,
  "message": "用户登录逻辑在哪里实现？",
  "top_k": 8
}
```

```json
{
  "conversation_id": "...",
  "message_id": "...",
  "answer": "登录逻辑主要在 AuthService.login ...",
  "citations": [
    {
      "file_path": "src/main/java/com/example/AuthService.java",
      "start_line": 42,
      "end_line": 78,
      "symbol": "AuthService.login",
      "supported": true
    }
  ],
  "mode": "llm",
  "usage": { "prompt_tokens": 1200, "completion_tokens": 180 }
}
```

`mode`：`llm` / `retrieval_only`。LLM 未配置时返回 `retrieval_only` 和检索摘要；无证据时 `answer` 明确写“证据不足”。

同一 `conversation_id` 的后续请求会带最近 6 条消息（累计不超过 4000 字符）作为对话历史，用于理解指代；引用仍只来自本轮检索。

### POST /api/workspaces/{workspace_id}/chat/stream

请求体同上，返回 `text/event-stream`（SSE）。额外字段：

- `regenerate: true`：复用会话里最后一条用户消息，删除其后的回答并重新生成；
- `edit_message_id`：编辑指定用户消息为本次 `message`，并删除它之后的所有消息后再生成。

事件顺序：

| event | data | 说明 |
|---|---|---|
| `meta` | `{conversation_id, citations, injection_warnings, skill, compacted}` | 检索完成，先给出会话 id、引用、技能名与是否压缩过历史 |
| `step` | `{id, tool, status, args, summary}` | 工具调用开始/结束 |
| `todo` | `{items: [{content, status}]}` | 任务清单更新 |
| `approval` | `{id, tool, args, server}` | 需要用户确认工具调用（MCP / 危险命令） |
| `question` | `{id, question, options, allow_free_text}` | `ask_user` 向用户提问 |
| `delta` | `{text}` | 增量 token |
| `done` | `{conversation_id, message_id, citations, unverified_refs, content, rewritten_refs}` | 回答落库完成；`content` 是补全引用后的最终文本 |
| `error` | `{message}` | 仅保存失败时出现 |

`approval` / `question` 需要客户端 `POST /api/workspaces/{id}/chat/interactions/{id}`：

```json
{ "approved": true, "answer": "使用方案 B" }
```

`approved` 用于审批，`answer` 用于提问；超时 300 秒未回复按拒绝/未回答处理。

```text
event: meta
data: {"conversation_id":"…","citations":[…]}

event: delta
data: {"text":"登录逻辑"}

event: done
data: {"conversation_id":"…","message_id":"…","citations":[…]}
```

LLM 未配置、或检索为空时，回退答案同样通过 `delta` 发送。客户端中断连接时，未完成的回答不会落库，已提交的用户消息保留。

### GET /api/workspaces/{workspace_id}/conversations?archived=&q=&limit=&offset=

默认返回未归档会话；`archived=true` 返回归档会话（设置里的“归档会话”）。
`q` 按标题模糊搜索，`limit` 默认 50（最大 100），`offset` 用于分页。

### PATCH /api/workspaces/{workspace_id}/conversations/{conversation_id}

重命名会话：

```json
{ "title": "新的会话名" }
```

### POST /api/workspaces/{workspace_id}/conversations/{conversation_id}/archive

```json
{ "archived": true }
```

归档后不再出现在 AI 面板的历史列表里；`archived: false` 表示恢复。

### DELETE /api/workspaces/{workspace_id}/conversations/{conversation_id}

只有**已归档**的会话可以删除（否则 409 `conversation_not_archived`），删除会级联清理消息。

### DELETE /api/workspaces/{workspace_id}/conversations/archived?older_than_days=30

批量删除超过保留期的归档会话，返回 `{ "deleted": 3 }`。

### GET /api/workspaces/{workspace_id}/conversations/{conversation_id}/context

最近一次请求的上下文用量（估算）：

```json
{
  "conversation_id": "…",
  "model": "qwen3.8-flash",
  "limit": 1000000,
  "used": 11872,
  "breakdown": {
    "system_prompt": 387, "instructions": 483, "memory": 39, "skills": 0,
    "history": 5, "user_message": 2304, "retrieval": 2219,
    "system_tools": 674, "mcp_tools": 5761
  },
  "updated_at": "…"
}
```

token 数是估算值：ASCII 4 字符 / token、非 ASCII 1 字符 / token；`limit` 来自
`LLM_CONTEXT_WINDOW`（默认 1,000,000）。

### GET /api/conversations/{conversation_id}/messages

消息项额外包含 `steps`（工具步骤）与 `todos`（任务清单），用于刷新后恢复执行过程。

### GET /api/workspaces/{workspace_id}/skills

返回项目与用户级 Skill（同名项目优先）：

```json
[{ "name": "reviewer", "description": "审查一个 diff", "source": "project" }]
```

### GET /api/workspaces/{workspace_id}/skills/{name}

技能详情：`body`、`allowed_tools`、`context`、`path`、`source`。

### POST /api/workspaces/{workspace_id}/skills

```json
{
  "name": "release-notes",
  "description": "整理发布说明",
  "body": "按提交记录输出…",
  "allowed_tools": ["Read", "Grep"],
  "context": "",
  "content": "",
  "overwrite": false
}
```

写入 `.codehive/skills/<name>/SKILL.md`；`content` 非空时按完整 SKILL.md 原样保存
（用于上传）。同名未 `overwrite` 返回 409。

### PATCH /api/workspaces/{workspace_id}/skills/{name}

局部更新项目级技能；字段都可省略，`name` 填了就是重命名：

```json
{ "name": "release-notes-v2", "description": "…", "body": "…",
  "allowed_tools": ["Read"], "context": "", "content": "" }
```

用户级技能只读（403）；重命名时不能同时提交完整 `content`。

### DELETE /api/workspaces/{workspace_id}/skills/{name}

删除项目级技能目录；用户级技能返回 403。

### GET /api/workspaces/{workspace_id}/instructions?path=

返回当前生效的 `AGENT.md`（全局 / 项目 / 局部）：

```json
[{ "scope": "project", "path": ".../AGENT.md", "text": "..." }]
```

`path` 是当前打开的文件（相对工作区根），带上时会追加该目录逐层向上的
`AGENT.md`（`AGENT.override.md` 优先）。

### GET /api/workspaces/{workspace_id}/memory

```json
{
  "project": ["用中文回复"],
  "global_": [],
  "text": "记忆（.../memory.md）：\n- ...",
  "hooks": ["pre_tool: read_file → python .codehive/hooks/guard.py"],
  "entries": [
    {
      "id": "a1b2c3d4-...",
      "scope": "project",
      "kind": "decision",
      "title": "接口统一使用 SSE",
      "content": "聊天接口使用 SSE，不引入 WebSocket。",
      "files": ["backend/app/api/chat.py"],
      "tags": ["api"],
      "source": "auto",
      "importance": 4,
      "confidence": 0.9,
      "pinned": false,
      "use_count": 2,
      "conversation_id": "6f1c...",
      "created_at": "2026-10-30T08:00:00Z",
      "last_used_at": "2026-11-02T09:00:00Z"
    }
  ]
}
```

Phase 1 起，`remember` / `/remember` 会同时写入归档记忆；回答前按当前问题检索
项目 + 全局记忆，注入 ≤ 1,200 字符的紧凑索引。`project` / `global_` / `text`
保持兼容；`entries` 是未失效归档记忆的结构化列表（最多 100 条）。

### GET /api/workspaces/{workspace_id}/memory/entries

查询参数：`query`（可选，非空时走混合检索）、`kind`、`scope`（project/global）、
`pinned`、`limit`（默认 50，最大 200）、`offset`。

```json
{
  "items": [
    {
      "id": "a1b2c3d4-...",
      "scope": "project",
      "kind": "decision",
      "title": "接口统一使用 SSE",
      "content": "聊天接口使用 SSE。",
      "files": ["backend/app/api/chat.py"],
      "tags": ["api"],
      "source": "auto",
      "importance": 4,
      "confidence": 0.9,
      "pinned": true,
      "use_count": 2,
      "conversation_id": "6f1c...",
      "created_at": "2026-10-30T08:00:00Z",
      "last_used_at": "2026-11-02T09:00:00Z"
    }
  ],
  "total": 1,
  "limit": 50,
  "offset": 0
}
```

`query` 非空时走混合检索，`total` 是本次召回数量（向量 + 关键词融合后的上限），
不是全库计数；无 `query` 时 `total` 是筛选后的总条数。

### POST /api/workspaces/{workspace_id}/memory/entries

```json
{
  "kind": "decision",
  "title": "接口统一使用 SSE",
  "content": "聊天接口使用 SSE。",
  "files": ["backend/app/api/chat.py"],
  "tags": ["api"],
  "importance": 4,
  "pinned": true,
  "scope": "project"
}
```

响应 `201`，返回单条 `MemoryEntryOut`。可选 `dedupe`（默认 `true`）用于控制是否
复用相同/相似条目；测试或基准构造冲突样本时可设为 `false`。

### PATCH /api/workspaces/{workspace_id}/memory/entries/{entry_id}

```json
{
  "title": "接口统一用 SSE",
  "content": "更新后的内容。",
  "files": ["backend/app/api/chat.py"],
  "tags": ["api", "streaming"],
  "importance": 5,
  "pinned": false
}
```

只传需要修改的字段；标题/内容变化会重新计算 embedding。

### DELETE /api/workspaces/{workspace_id}/memory/entries/{entry_id}?hard=false

默认归档（`archived` 非空，不再注入）；`hard=true` 永久删除。

```json
{ "archived": true, "deleted": false }
```

### POST /api/workspaces/{workspace_id}/memory/search

```json
{ "query": "接口用什么", "kind": "decision", "scope": "project", "limit": 8 }
```

返回结构化条目和紧凑索引：

```json
{
  "items": [{ "id": "a1b2c3d4-...", "title": "接口统一使用 SSE" }],
  "index": "[#a1b2c3d4] 决策 · 接口统一使用 SSE · 2026-10-30 · backend/app/api/chat.py"
}
```

### POST /api/workspaces/{workspace_id}/memory/reflect?force=true

对项目与全局记忆做一次反思：同题冲突保留最新、相似条目合并、低价值旧条目归档、
重新渲染 core memory。

```json
{ "merged": 1, "superseded": 2, "archived": 0, "promoted": 1, "skipped": false }
```

`force=false` 时按 `MEMORY_REFLECT_INTERVAL_HOURS` 限流；近期已经整理过则返回
`skipped: true`。

### POST /api/workspaces/{workspace_id}/memory/consolidate?force=true

同时整理项目级与用户级记忆（LLM 合并，失败时去重）：

```json
{
  "project": { "before": 18, "after": 12, "changed": true, "used_llm": true,
               "text": "- ...", "notes": [] },
  "global_": { "before": 3, "after": 2, "changed": true, "used_llm": false,
               "text": "- ...", "notes": [] }
}
```

### GET /api/workspaces/{workspace_id}/mcp

返回配置里的服务器；只对 `enabled: true` 的服务器探测工具：

```json
[{ "name": "echo", "command": "npx", "url": "", "args": [], "transport": "stdio",
   "enabled": true, "require_approval": true, "env_keys": [],
   "tools": [{ "name": "echo", "description": "Echo text" }], "error": "" }]
```

### POST /api/workspaces/{workspace_id}/mcp/servers

```json
{
  "name": "demo",
  "command": "npx",
  "args": ["-y", "@scope/server"],
  "env": {"TOKEN": "..."},
  "url": "",
  "enabled": true,
  "require_approval": true,
  "overwrite": false
}
```

写入项目级 `.codehive/mcp.json`（合并已有服务器）；`command` 与 `url` 至少填一个，
同名未 `overwrite` 返回 409。

### PATCH /api/workspaces/{workspace_id}/mcp/servers/{name}

局部更新项目级服务器；`env` 不传表示保留原有环境变量：

```json
{ "command": "node", "args": ["server.js"], "url": "",
  "enabled": true, "require_approval": false, "env": {"TOKEN": "..."} }
```

### DELETE /api/workspaces/{workspace_id}/mcp/servers/{name}

从项目级配置里移除服务器；其它配置文件里的同名服务器不受影响。

## 8. 多智能体

> Agent 运行结束时会把 `answer` 里的 `path:line` 与当前索引核对，结果里附带
> `verified_refs`（数量）与 `unverified_refs`（未能核实的原始引用）。


### POST /api/workspaces/{workspace_id}/agent-runs

```json
{
  "goal": "为 AuthService.login 生成单元测试并运行",
  "mode": "multi",
  "conversation_id": null
}
```

```json
{
  "id": "run-uuid",
  "status": "pending",
  "task_type": "test_generation",
  "goal": "...",
  "created_at": "..."
}
```

### GET /api/workspaces/{workspace_id}/agent-runs?limit=20

### GET /api/agent-runs/{run_id}

返回 run、plan、blackboard 摘要、steps、tool_calls、result。

### POST /api/agent-runs/{run_id}/approve

```json
{ "gate": "plan", "decision": "approved", "comment": "按这个计划执行" }
```

`gate`：`plan` / `diff`。未审批的 diff 不会写入工作区。

### POST /api/agent-runs/{run_id}/resume

只接受 `status=failed` 的 run；后台重新执行。change / review 任务若已有 patch，
会复用 patch、跳过 coder，重跑 tester / reviewer；成功后回到 diff 审批。

状态不允许时返回 409 `invalid_run_state`。

### POST /api/agent-runs/{run_id}/apply

把该运行产出但尚未落盘的 patch 重新应用到工作区；已落盘返回 409：

```json
{ "run_id": "...", "applied": true, "files": ["src/main/java/.../Order.java"] }
```

### GET /api/agent-runs/{run_id}/events（P1）

SSE 事件：

```text
event: agent.step.started
data: {"step_id":"...","agent":"retriever","index":1}

event: agent.approval.required
data: {"gate":"diff","diff":"..."}

event: agent.completed
data: {"status":"completed","result":{...}}
```

## 9. 测试与沙箱

### POST /api/workspaces/{workspace_id}/tests/run

```json
{ "target": null, "timeout_seconds": 300 }
```

返回 `202` 和一条 `status="queued"` 的运行记录；执行在后台进行，客户端轮询
`GET /api/workspaces/{workspace_id}/tests` 直到状态变成 passed / failed / error / timeout。
同一工作区已有 queued / running 运行时返回 `409 test_running`。

后端根据语言和 manifest 选择固定命令，不接受任意命令。

```json
{
  "id": "test-run-uuid",
  "status": "passed",
  "language": "python",
  "command": "python -m pytest -q",
  "exit_code": 0,
  "stdout": "....\n3 passed in 1.2s",
  "stderr": "",
  "duration_ms": 1400
}
```

状态：`passed` / `failed` / `error` / `timeout`。

### POST /api/workspaces/{workspace_id}/tests/generate

为指定符号生成一个测试文件，并在**临时副本**里执行；不写入主工作区。

```json
{ "target": "app.discount.PercentageDiscount.discount_for", "timeout_seconds": 300 }
```

返回 `202` 和一条 `kind="generated"`、`status="queued"` 的记录；生成与执行在后台进行，
客户端轮询 `GET /api/workspaces/{workspace_id}/tests` 直到状态结束。完成后的记录：

```json
{
  "kind": "generated",
  "language": "python",
  "command": "python -m pytest tests/test_generated_discount_for.py",
  "status": "passed",
  "exit_code": 0,
  "summary": { "passed": 4, "failed": 0 },
  "artifact": {
    "target": "app.discount.PercentageDiscount.discount_for",
    "test_path": "tests/test_generated_discount_for.py",
    "test_code": "from __future__ import annotations
...",
    "run_target": "tests/test_generated_discount_for.py",
    "generation_tokens_in": 900,
    "generation_tokens_out": 400
  },
  "duration_ms": 12000
}
```

同一工作区已有 queued / running 记录时返回 `409 test_running`（测试运行与生成共用这个闸门）。

### GET /api/workspaces/{workspace_id}/tests

### GET /api/test-runs/{test_run_id}

## 10. 指标

### GET /api/metrics/overview

```json
{
  "workspaces": 3,
  "indexed_workspaces": 2,
  "files": 1200,
  "symbols": 8000,
  "chunks": 15000,
  "agent_runs": 24,
  "agent_success_rate": 0.62,
  "test_runs": 18,
  "test_pass_rate": 0.55,
  "tokens": 320000,
  "estimated_cost_usd": 1.84
}
```

### GET /api/workspaces/{workspace_id}/metrics

返回该工作区的索引统计、检索指标、运行统计、语言分布。

### GET /api/benchmarks?suite=A

返回 benchmark run 列表和指标，供论文表格。

## 11. AI 模型配置

运行时配置保存在 `ai_settings` 单行表，优先于 `.env`；保存后立即对问答、Agent 与新索引生效，无需重启。API Key 只以掩码形式返回。

### GET /api/ai/config

```json
{
  "llm": {
    "provider": "qwen",
    "base_url": "https://maas.qianwenaiapi.com/compatible-mode/v1",
    "model": "qwen3.7-plus",
    "api_key_set": true,
    "api_key_hint": "••••X4Fw",
    "temperature": 0.1,
    "max_tokens": 2048,
    "configured": true
  },
  "embedding": {
    "provider": "qwen",
    "base_url": "https://maas.qianwenaiapi.com/compatible-mode/v1",
    "model": "qwen3.7-text-embedding",
    "api_key_set": true,
    "api_key_hint": "••••X4Fw",
    "dim": 1024,
    "configured": true
  },
  "catalog": {
    "llm": [{ "id": "qwen", "label": "通义千问 · 千问 MaaS", "models": [], "requires_key": true, "custom": false }],
    "embedding": [{ "id": "qwen", "label": "通义千问 · 千问 MaaS", "models": [], "requires_key": true, "custom": false }]
  }
}
```

`catalog` 返回全部预设供应商与模型建议，前端据此渲染下拉框；所有字段仍可手动修改，`custom` 表示自定义端点。

### PUT /api/ai/config

```json
{
  "llm": { "provider": "qwen", "base_url": "...", "model": "qwen3.7-plus", "api_key": "sk-..." },
  "embedding": { "provider": "qwen", "model": "qwen3.7-text-embedding" }
}
```

- 两个字段都可选；`api_key` 省略表示保留已保存的 Key，传空串表示清除。
- `provider` 必须是 `catalog` 中的 id；`base_url` 仅接受 http(s) 且不得内嵌凭据。
- 向量维度固定为建表时的 `EMBEDDING_DIM`，请求里不接受修改。
- 更换向量模型后需重建索引，旧快照仍保留旧向量。

### POST /api/ai/test

```json
{ "target": "llm" }
```

用当前（或请求体中携带的草稿）配置发起一次最小调用，不落库。返回：

```json
{ "ok": true, "target": "llm", "latency_ms": 3560, "model": "qwen3.7-plus", "detail": "ok", "dim": null }
```

`target` 取 `llm` / `embedding`；`embedding` 会校验返回维度与索引列一致。

### GET /api/health

额外返回 `llm_model` 与 `embedding_model`，便于前端显示当前生效的模型。

## 12. 状态码与错误码

| HTTP | 场景 |
|---|---|
| 200 | 查询成功 |
| 201 | 创建成功 |
| 202 | 异步任务已接受 |
| 204 | 删除成功 |
| 400 | 参数错误 |
| 403 | 路径 / 权限拒绝 |
| 404 | 资源不存在 |
| 409 | 冲突（重复工作区、索引运行中） |
| 413 | 文件过大 |
| 415 | 二进制 / 不支持的类型 |
| 422 | Pydantic 校验失败 |
| 500 | 未处理异常 |

错误码前缀：`FS_`、`WORKSPACE_`、`GIT_`、`INDEX_`、`FILE_`、`CHAT_`、`AGENT_`、`TEST_`、`SANDBOX_`。

## 13. 兼容性

- API 版本前缀暂不加入 URL；破坏性变更时加 `/api/v2`。
- 前端类型定义与本文档同步；字段新增必须可选，删除必须走版本。
- SSE 为 P1；Phase 0 前端使用轮询（索引任务 1s，克隆任务 2s）。
