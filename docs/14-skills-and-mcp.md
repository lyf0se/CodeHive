# 14 · Agents 与 MCP

> 版本：v0.1 · 2026-10-30

## 1. Agents

### 1.1 目录与格式

技能放在 `skills/` 下一个目录，入口文件是 `SKILL.md`（`AGENT.md` 只用于约束模型的规则）：

1. `<workspace>/.codehive/skills/<name>/SKILL.md`（项目，最高）
2. `<workspace>/.agents/skills/<name>/SKILL.md`
3. `~/.codehive/skills/<name>/SKILL.md`
4. `~/.agents/skills/<name>/SKILL.md`

`.codehive` 优先于 `.agents`，项目级优先于用户级。

内置技能（`.codehive/skills`）：`code-review`、`impact-analysis`、`test-generation`、`experiment-report`、`git-summary`。

`SKILL.md` 用 frontmatter 描述：

```markdown
---
name: reviewer
description: 审查一个 diff 的正确性与最小性
allowed-tools: [Read, Grep]
context: fork
---

这里是技能正文，会原样进入系统提示。
可以用 $ARGUMENTS 引用 /reviewer 后面的参数。
以 ! 开头的行会在调用时执行，例如：
!git diff --stat
```

缺少 `name` 时用目录名；正文最多读取 20,000 字符。

| 字段 | 作用 |
|---|---|
| `allowed-tools` | 逗号或空格分隔；非空时只向模型暴露这些工具（`Read`→`read_file`、`Grep`/`Glob`→`search_code`、`LS`→`list_dir`、`Task`→`run_subagent`；`ask_user`/`todo_write` 始终可用） |
| `context: fork` | 技能正文交给只读子代理执行，不进主上下文 |

`$ARGUMENTS` 替换为 `/name` 后的参数；没有占位符时把参数附在正文末尾。
`!command` 只在声明了 `allowed-tools: Bash` 时执行，输出按不可信数据注入；
命中危险模式（`rm -rf`、`git push`、`git reset --hard`、`shutdown`、`sudo`、
`curl | sh` 等）时必须由用户在前端逐条确认，非流式接口直接跳过。

### 1.2 调用方式

在 AI 助手里输入 `/name 你的请求`：

- `/name` 必须是已发现的技能名，否则按普通文本处理
- 技能正文作为一条 system 消息注入，问题本身仍用于检索
- 没有参数时，问题退化为“请按照技能 name 的说明处理当前请求”
- 回答上方会显示技能名徽章；`meta` 事件里带 `skill` 字段

接口：`GET /api/workspaces/{workspace_id}/skills` → `[{name, description, source}]`。

设置 → 技能 支持查看详情、新建/上传、编辑（可改名）、删除；用户级技能只读。
对应接口：`GET/PATCH/DELETE /skills/{name}`。

输入 `/` 会弹出 Agent 菜单，支持按名字过滤，`↑/↓` 选择、`Enter` 插入、`Esc` 关闭；
点击也可以直接插入 `/name `。Agent 正文注入上限 8,000 字符。

## 1.3 AGENT.md（项目 / 全局指令）

对齐 Codex 的指令链，注入到问答、Supervisor、规划与分析提示中：

1. `~/.codehive/AGENT.md`（全局）
2. `<workspace>/AGENT.md`
3. `<workspace>/.agents/AGENT.md`
4. `<workspace>/.codehive/AGENT.md`

规则：

- 只读 `AGENT.md`，不读取 `~/.agents/AGENT.md`，也不再读取 `AGENTS.md`；
- 按上面的顺序拼接，越靠后越具体、优先级越高；
- 同目录存在 `AGENT.override.md` 时优先使用它；
- 聊天请求带 `path`（当前打开的文件）时，再按目录逐层向上补充 `<dir>/AGENT.md`；
- 合计上限 32 KiB（对齐 Codex 的 `project_doc_max_bytes`）；
- `GET /api/workspaces/{workspace_id}/instructions` 返回当前生效的全部文件与来源路径。

## 1.4 Hooks（工具前后脚本）

`<workspace>/.codehive/hooks.json`（项目级）与 `~/.codehive/hooks.json`（全局）：

```json
{
  "hooks": {
    "pre_tool": [
      {"matcher": "read_file,search_code", "command": "python .codehive/hooks/guard.py",
       "timeout": 10, "enabled": true}
    ],
    "post_tool": [
      {"matcher": "*", "command": "python .codehive/hooks/audit.py", "enabled": true}
    ]
  }
}
```

- stdin 一行 JSON：`{event, tool, arguments, workspace}`（post 还带 `output`）
- 退出码 2 或 stdout `{"decision":"block","reason":"..."}` 阻止本次工具调用
- stdout 文本或 `{"note": "..."}` 作为附注写回工具结果
- 单条必须 `"enabled": true`；危险命令会被跳过
- `GET /api/workspaces/{id}/memory` 会列出当前生效的 hooks

## 1.5 记忆

`.codehive/memory.md`（项目）与 `~/.codehive/memory.md`（全局），每轮注入上限
4,000 字符。写入方式：`/remember 内容` 或 `remember` 工具。

条目数 ≥ 15 或长度超过 70% 时，回答结束后后台整理一次；`/memory` 强制整理并
直接返回结果。接口：`GET /workspaces/{id}/memory`、
`POST /workspaces/{id}/memory/consolidate`。

## 2. @ 文件引用
在消息里写 `@相对路径`（最多 3 个，每个 20,000 字符）：

- 路径经过工作区路径守卫，越界或不存在会被忽略
- 文件内容以 `<file path="...">` 定界块加入上下文，和检索结果一起按不可信内容处理
- 被引用的文件会出现在引用列表里（score=0），可以点击跳到编辑器

输入 `@` 会弹出文件名搜索菜单（走 `/files` 索引搜索），`↑/↓` 选择、`Enter` 插入，
点击同样可以插入 `@path `。

## 3. MCP

### 3.1 配置

配置文件按顺序合并（同名服务器先出现的优先）：

1. `<workspace>/.codehive/mcp.json`
2. `<workspace>/.agents/mcp.json`
3. `~/.codehive/mcp.json`
4. `~/.agents/mcp.json`
5. `<workspace>/.mcp.json`（兼容 Claude Code，最后兜底）

格式：

```json
{
  "mcpServers": {
    "echo": {
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-everything"],
      "env": { "TOKEN": "..." },
      "enabled": true
    }
  }
}
```

安全边界：

- 全局开关 `MCP_ENABLED`（默认 true）
- **单个服务器必须显式 `"enabled": true`**，否则不会被启动
- 支持 stdio（`command` + `args` + `env`）和 Streamable HTTP（`url`）；
  HTTP 响应同时支持 `application/json` 与 `text/event-stream`

### 3.2 工具调用

- 启用的服务器在首轮对话时握手、`tools/list`，结果缓存 60 秒
- 工具名以 `server__tool` 暴露给模型；输入 schema 直接透传
- 对话准备阶段最多两轮工具调用：模型选工具 → 执行 → 结果作为 `tool` 消息 → 最后一轮流式回答
- 工具失败会以 `{ok: false, error}` 回给模型，不中断对话

### 3.3 接口

`GET /api/workspaces/{workspace_id}/mcp`：

```json
[
  {
    "name": "echo",
    "command": "npx",
    "enabled": true,
    "tools": [{ "name": "echo", "description": "Echo text" }],
    "error": ""
  }
]
```

只对启用的服务器探测工具；启动失败时 `error` 给出原因，不影响其他服务器。

## 4. Agent 能力（问答侧）

### 4.1 内置工具

| 工具 | 作用 |
|---|---|
| `search_code` | 在当前索引里混合检索，返回路径、行号、符号与片段 |
| `read_file` | 读取工作区文件的指定行（默认 120 行，路径守卫） |
| `list_dir` | 列出目录直接子项 |
| `todo_write` | 维护任务清单，前端渲染成 checklist |
| `remember` | 把长期偏好写入 `.codehive/memory.md` |

MCP 工具与内置工具一起暴露给模型（`server__tool`），最多三轮工具调用后进入
流式回答。

### 4.2 任务与步骤展示

SSE 在原有的 `meta / delta / done / error` 之外新增：

- `step`：`{id, tool, status: running|done|error, args, summary}`，每次工具调用两条；
- `todo`：`{items: [{content, status}]}`，来自 `todo_write`。

前端把步骤渲染成工具 chip，把 todo 渲染成带状态圆点的清单。

### 4.3 中断

工具循环放在流式生成器内部。用户点「停止生成」会中断 HTTP 请求，服务端
`CancelledError` 同时取消正在执行的工具与 LLM 请求，不会留下后台任务。

### 4.4 人工介入

- **工具审批**：MCP 工具默认弹窗请求确认，可拒绝；服务器配置 `"requireApproval": false` 可关闭。
  前端收到 `approval` 事件后展示工具名与参数，用户选择后
  `POST /workspaces/{id}/chat/interactions/{id}` 回传结果。
- **ask_user**：信息不足或存在多个方案时，模型调用 `ask_user`，前端弹出问题与选项
  （可自由输入），回答作为工具结果返回，模型继续执行。
- 等待期间点「停止生成」会取消等待，不会留下挂起的工具调用。

### 4.5 长期记忆

- 工作区：`<workspace>/.codehive/memory.md`
- 全局：`~/.codehive/memory.md`
- 上限 4,000 字符，作为 system 消息注入
- 两种写入方式：模型调用 `remember` 工具；或用 `/remember 你的偏好` 直接写入

### 4.6 导入 Claude 的 MCP 配置

`POST /api/workspaces/{id}/mcp/import` 读取 `~/.claude.json`（全局 `mcpServers`
与 `projects[<workspace>].mcpServers`），把 command/args/env/url 合并进
`.codehive/mcp.json`，默认 `enabled: true`。`.codehive/mcp.json` 已加入
`.gitignore`，避免把服务器环境变量提交进仓库。

## 5. 已知限制

- 工具步骤只存在于当前流式回答，刷新后不会从历史恢复
- 工具循环固定最多 3 轮，复杂任务可能需要更多轮次
- AGENT.md 目前注入问答、Supervisor、规划/分析；change 链路的 coder/reviewer 提示还没有接入
- 指令链只读工作区根，尚未按当前文件路径做嵌套发现
- 技能正文按 8,000 字符截断，仍可能占用较多上下文
- HTTP 传输没有实现重连与通知流（只处理请求-响应）
