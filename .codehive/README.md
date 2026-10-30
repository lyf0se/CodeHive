# .codehive

CodeHive 自己的本地 Agent 配置目录，对应 Claude Code 的 `.claude`。
同时兼容更通用的 `.agent` 目录；查看顺序（先出现的优先）：

1. `<工作区>/.agent/skills`、`<工作区>/.agent/mcp.json`
2. `<工作区>/.codehive/skills`、`<工作区>/.codehive/mcp.json`
3. `~/.agent/skills`
4. `~/.codehive/skills`、`~/.codehive/mcp.json`

## skills/

每个技能一个目录，入口是 `SKILL.md`：

```markdown
---
name: code-review
description: 一句话说明什么时候用它
---

技能正文，会作为系统提示注入。
```

在 AI 助手里输入 `/code-review 你的请求` 调用；输入 `/` 会弹出技能菜单。

## mcp.json

MCP 服务器配置，格式与 Claude Code 的 `.mcp.json` 相同：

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

- 支持 `command`（stdio）和 `url`（Streamable HTTP）两种
- **必须显式写 `"enabled": true`** 才会被启动
- 全局开关是后端环境变量 `MCP_ENABLED`，默认打开
