# .codehive

CodeHive 自己的 Agent 配置目录（对位 Claude Code 的 `.claude`、Codex 的 `~/.codex`）。
查找顺序：`.codehive` 优先于 `.agents`，项目级优先于用户级。

## AGENT.md

项目指令：`<工作区>/.codehive/AGENT.md`（也支持 `<工作区>/AGENT.md` 和 `<工作区>/.agents/AGENT.md`）。
多个文件按“全局 → 项目根 → .agents → .codehive”拼接，越靠后越具体、优先级越高；合计上限 32 KiB。

当前打开文件所在目录的 `AGENT.md`（或 `AGENT.override.md`）会在上述文件之后追加，
用于给某个子目录补充更具体的规则。

## skills/

每个技能一个目录，入口文件是 `SKILL.md`（`AGENT.md` 只用于规则）：

```markdown
---
name: code-review
description: 一句话说明什么时候用它
allowed-tools: [Read, Grep]
---

Agent 正文，会作为系统提示注入。$ARGUMENTS 是 /code-review 后面的参数。
```

- `allowed-tools` 限制技能可用的工具（`Read`/`Grep`/`LS`/`Task` 会自动映射）
- `context: fork` 让技能在只读子代理里执行，正文不进主上下文
- 以 `!` 开头的行会在调用时执行，需声明 `allowed-tools: Bash`；危险命令会弹窗确认

在 AI 助手里输入 `/code-review 你的请求` 调用；输入 `/` 会弹出菜单。

内置技能：`code-review`、`impact-analysis`、`test-generation`、`experiment-report`、`git-summary`。

## memory.md

长期记忆，每轮注入（上限 4,000 字符）：

- `/remember 内容` 或让助手调用 `remember` 工具写入；
- 条目数 ≥ 15 或长度超过 70% 时，回答结束后自动整理；
- `/memory` 强制整理并直接返回整理结果；
- `GET /api/workspaces/{id}/memory` 查看项目/全局条目与生效的 hooks。

Phase 1–2（2026-11-02）起，`memory.md` 是 core memory；归档记忆另存
`memory_entries`，回答前按当前问题检索并注入紧凑索引：

- `/remember` 与 `remember` 工具同时写 core 和归档记忆；
- `remember` 支持 `kind`、`scope`（project/global）与 `pinned`；
- 助手可用 `search_memory` 搜索记忆索引，再用 `get_memory` 按 ID 取全文；
- `GET /api/workspaces/{id}/memory` 的 `entries` 返回结构化归档记忆；
- 设置 → 记忆 可搜索、筛选、置顶、编辑、归档、永久删除与“整理记忆”；
- 反思会合并相似条目、保留同题最新内容、归档低价值旧条目，并重新渲染 core memory；
- AgentRun 结束会生成一条 `episode` 记忆（目标、结论、评审、涉及文件）；
- 自动提取开关：`MEMORY_V2_ENABLED`、`MEMORY_AUTO_EXTRACT_ENABLED`；
- 自动块用 `<!-- codehive:auto:start/end -->` 隔离，不会覆盖手工内容。

`memory.md` 已加入 `.gitignore`。

## hooks.json

工具调用前后执行的脚本（示例见 `hooks.example.json`）：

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

- stdin 收到 `{event, tool, arguments, workspace}`（post 还带 `output`）
- 退出码 2 或 `{"decision": "block", "reason": "..."}` 阻止本次工具调用
- stdout 文本或 `{"note": "..."}` 作为附注写回工具结果
- 单条必须显式 `"enabled": true`；危险命令（`rm -rf`、`git push` 等）会被跳过
- 项目级与 `~/.codehive/hooks.json` 都会加载，项目级先执行

## mcp.json

MCP 服务器配置（与 Claude Code 的 `.mcp.json` 同格式）：

```json
{
  "mcpServers": {
    "everything": {
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-everything"],
      "enabled": true
    }
  }
}
```

- 支持 `command`（stdio）和 `url`（Streamable HTTP）
- **必须显式写 `"enabled": true`** 才会启动
- 从 `~/.claude.json` 导入：`POST /api/workspaces/{id}/mcp/import`
- `mcp.json` 与 `memory.md` 已加入 `.gitignore`，避免提交本地凭据
