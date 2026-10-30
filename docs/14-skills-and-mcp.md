# 14 · Skills 与 MCP

> 版本：v0.1 · 2026-10-30

## 1. Skills

### 1.1 目录与格式

目录约定：`<root>/.agents/skills/<name>/SKILL.md`（也兼容 `.agent` 与 `.codehive`）。

查看顺序（同名时先出现的优先）：

1. `<workspace>/.agent/skills`
2. `<workspace>/.agents/skills`
3. `<workspace>/.codehive/skills`
4. `~/.agents/skills`
5. `~/.codehive/skills`

不再读取 `.claude/skills`。项目级覆盖用户级，`.agent` / `.agents` 优先于 `.codehive`。

内置技能（`.codehive/skills`）：`code-review`、`impact-analysis`、`test-generation`、`experiment-report`。

`SKILL.md` 用 frontmatter 描述：

```markdown
---
name: reviewer
description: 审查一个 diff 的正确性与最小性
---

这里是技能正文，会原样进入系统提示。
```

缺少 `name` 时用目录名；正文最多读取 20,000 字符。

### 1.2 调用方式

在 AI 助手里输入 `/name 你的请求`：

- `/name` 必须是已发现的技能名，否则按普通文本处理
- 技能正文作为一条 system 消息注入，问题本身仍用于检索
- 没有参数时，问题退化为“请按照技能 name 的说明处理当前请求”
- 回答上方会显示技能名徽章；`meta` 事件里带 `skill` 字段

接口：`GET /api/workspaces/{workspace_id}/skills` → `[{name, description, source}]`。

输入 `/` 会弹出技能菜单，支持按名字过滤，`↑/↓` 选择、`Enter` 插入、`Esc` 关闭；
点击也可以直接插入 `/name `。技能正文注入上限 8,000 字符。

## 1.3 AGENT.md（项目 / 全局指令）

对齐 Codex 的 AGENT.md 约定，注入到问答、Supervisor、规划与分析提示中：

- 项目级：`<workspace>/AGENT.md`、`AGENTS.md`、`.codehive/AGENTS.md`
- 全局级：`~/.agents/AGENTS.md`、`~/.agents/AGENT.md`、`~/.codex/AGENTS.md`

规则：

- 每级只取第一个存在的文件，单文件上限 8,000 字符；
- 拼接顺序是“全局在前、项目在后”，项目约定优先级更高；
- `AGENT.md` 优先于 `AGENTS.md`；
- `GET /api/workspaces/{workspace_id}/instructions` 返回当前生效的两份文本与来源路径。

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

1. `<workspace>/.agent/mcp.json`
2. `<workspace>/.agents/mcp.json`
3. `<workspace>/.codehive/mcp.json`
4. `~/.agents/mcp.json`
5. `~/.codehive/mcp.json`
6. `<workspace>/.mcp.json`（兼容 Claude Code，最后兜底）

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

### 4.4 长期记忆

- 工作区：`<workspace>/.codehive/memory.md`
- 全局：`~/.codehive/memory.md`
- 上限 4,000 字符，作为 system 消息注入
- 两种写入方式：模型调用 `remember` 工具；或用 `/remember 你的偏好` 直接写入

### 4.5 导入 Claude 的 MCP 配置

`POST /api/workspaces/{id}/mcp/import` 读取 `~/.claude.json`（全局 `mcpServers`
与 `projects[<workspace>].mcpServers`），把 command/args/env/url 合并进
`.codehive/mcp.json`，默认 `enabled: true`。`.codehive/mcp.json` 已加入
`.gitignore`，避免把服务器环境变量提交进仓库。

## 5. 已知限制

- MCP 工具没有人工审批环节，启用即执行；生产环境应增加确认步骤
- 工具步骤只存在于当前流式回答，刷新后不会从历史恢复
- 工具循环固定最多 3 轮，复杂任务可能需要更多轮次
- AGENT.md 目前注入问答、Supervisor、规划/分析；change 链路的 coder/reviewer 提示还没有接入
- 技能正文按 8,000 字符截断，仍可能占用较多上下文
- HTTP 传输没有实现重连与通知流（只处理请求-响应）
