# .codehive

CodeHive 自己的 Agent 配置目录（对位 Claude Code 的 `.claude`、Codex 的 `~/.codex`）。
查找顺序：`.codehive` 优先于 `.agents`，项目级优先于用户级。

## AGENT.md

项目指令：`<工作区>/.codehive/AGENT.md`（也支持 `<工作区>/AGENT.md` 和 `<工作区>/.agents/AGENT.md`）。
多个文件按“全局 → 项目根 → .agents → .codehive”拼接，越靠后越具体、优先级越高；合计上限 32 KiB。

## agents/

每个 Agent 一个目录，入口统一是 `AGENT.md`（不再使用 `SKILL.md`）：

```markdown
---
name: code-review
description: 一句话说明什么时候用它
---

Agent 正文，会作为系统提示注入。
```

在 AI 助手里输入 `/code-review 你的请求` 调用；输入 `/` 会弹出菜单。

内置 Agent：`code-review`、`impact-analysis`、`test-generation`、`experiment-report`。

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
