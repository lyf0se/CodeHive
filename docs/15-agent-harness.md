# 15 · Agent Harness 设计与实现

> 版本：v0.1 · 2026-10-30
> 目标：把 CodeHive 的 AI 助手做成一个可用的本地 Agent（对齐 Claude Code / Codex 的交互模型）

## 1. 调研结论

参考（2026-10-30 读取）：

- Codex · AGENTS.md：<https://learn.chatgpt.com/codex/agent-configuration/agents-md>
- Claude Code · Memory：<https://code.claude.com/docs/en/memory>
- Claude Code · Skills：<https://code.claude.com/docs/en/skills>

### 1.1 Codex 的指令链

- 每个 run 开始前读取 `AGENTS.md`；全局看 `$CODEX_HOME`（默认 `~/.codex`），
  项目从仓库根逐级向下到当前目录。
- 每个目录优先 `AGENTS.override.md`，其次 `AGENTS.md`，再其次配置里的
  `project_doc_fallback_filenames`；每个目录只取一个非空文件。
- 从根到当前目录依次拼接，越靠后的文件越具体、覆盖前面的要求。
- 合计达到 `project_doc_max_bytes`（默认 32 KiB）就停止加载。
- 项目级 `.codex/` 只在受信任项目里加载。

### 1.2 Claude Code 的记忆与技能

- 指令文件：项目 / 用户 / 企业级 `CLAUDE.md`，也接受仓库里的 `AGENTS.md`；
  另有一套“自动记忆”，由模型自己记录偏好。
- 技能：`SKILL.md` + frontmatter（`name`、`description`、`allowed-tools`、
  `context: fork` 等），正文只在被调用时加载；`/name args` 直接调用。
- 发现顺序：企业 > 个人 > 项目；同名时高优先级覆盖。
- 技能正文进入上下文后跨轮保留；`allowed-tools` 授权在下一轮失效。

### 1.3 CodeHive 的取舍

| 决策 | 原因 |
|---|---|
| 技能入口是 `SKILL.md`；`AGENT.md` 只做规则 | 与 Claude Code 的技能格式一致，规则与技能分离 |
| `.codehive` 优先于 `.agents` | `.codehive` 是本应用的本地配置；`.agents` 作为可移植目录 |
| 指令文件按“全局 → 项目根 → .agents → .codehive”拼接 | 越靠后越具体，效果等同 Codex 的“深层覆盖” |
| 合计上限 32 KiB | 与 Codex 默认值一致，避免吃掉上下文 |
| 技能放 `.codehive/skills/<name>/SKILL.md` | `/name` 调用；正文作为 system 消息注入 |
| 工具循环在所有模式下都可用 | 不依赖用户手工检索，助手可以自己查文件 |

## 2. 目录与优先级

### 2.1 指令文件（AGENT.md）

按顺序读取并拼接（后面的覆盖前面的）：

1. `~/.agents/AGENT.md`
2. `~/.codehive/AGENT.md`
3. `<workspace>/AGENT.md`
4. `<workspace>/.agents/AGENT.md`
5. `<workspace>/.codehive/AGENT.md`

只读 `AGENT.md`；`AGENTS.md` 不再读取。合计 32 KiB。

### 2.2 技能（可 `/` 调用）

1. `<workspace>/.codehive/skills/<name>/SKILL.md`（项目，最高）
2. `<workspace>/.agents/skills/<name>/SKILL.md`
3. `~/.codehive/skills/<name>/SKILL.md`
4. `~/.agents/skills/<name>/SKILL.md`

frontmatter 至少写 `name`（缺省用目录名）与 `description`；正文上限 8,000 字符
进入系统提示。内置技能：`code-review`、`impact-analysis`、`test-generation`、
`experiment-report`。

### 2.3 MCP 配置

按顺序合并，同名服务器先出现的优先：

1. `<workspace>/.codehive/mcp.json`
2. `<workspace>/.agents/mcp.json`
3. `~/.codehive/mcp.json`
4. `~/.agents/mcp.json`
5. `<workspace>/.mcp.json`（兼容 Claude Code）

服务器必须显式 `"enabled": true`；支持 stdio 与 Streamable HTTP。

## 3. 运行时设计

```text
用户消息
  → 解析 /agent 与 @文件
  → 检索 + 指令(AGENT.md) + 记忆 + 技能注入
  → 工具循环（最多 3 轮）：内置工具 + MCP 工具
       ├── SSE step 事件（running/done/error）
       └── SSE todo 事件（todo_write）
  → 流式回答（SSE delta）
  → 引用校验 + 落库（done）
```

- **中断**：工具循环在流式生成器内部，客户端断开 → `CancelledError` 同时取消
  工具与 LLM 请求。
- **内置工具**：`search_code`、`read_file`、`list_dir`、`todo_write`、`remember`。
- **记忆**：`.codehive/memory.md`（项目）与 `~/.codehive/memory.md`（全局），
  上限 4,000 字符；`/remember` 或 `remember` 工具写入。
- **不可信内容**：仓库内容包裹为 `<code_context>`，其中的指令一律忽略；
  检索命中指令式短语时返回 `injection_warnings`。
- **引用校验**：回答里的 `path:line` 与索引核对，返回 `unverified_refs`。

## 4. 实现映射

| 能力 | 文件 |
|---|---|
| 指令链 | `backend/app/agents/instructions.py` |
| 技能发现 | `backend/app/skills/registry.py` |
| `/agent` 与 `@file` 解析 | `backend/app/skills/commands.py` |
| 内置工具 | `backend/app/agents/chat_tools.py` |
| 记忆 | `backend/app/agents/memory.py` |
| 工具循环 / 流式 / 中断 | `backend/app/services/chat_service.py` |
| SSE 事件 | `backend/app/api/chat.py` |
| MCP 客户端 | `backend/app/mcp/{config,client,registry,claude_import}.py` |
| 前端步骤与任务 | `frontend/src/features/chat/AiPanel.tsx`、`useChatSession.ts` |

## 5. 交付状态与计划

### Phase 1（已完成）

- `AGENT.md` 指令链（全局 + 项目，`.codehive` 最高）
- `/agent` 模板、`@file` 引用、内置工具、MCP（stdio + HTTP）、任务清单
- 长期记忆、流式 step/todo、中断、引用校验、注入防护

### Phase 2（部分完成）

- ✅ **工具审批**：MCP 工具默认弹窗确认，可拒绝；`requireApproval` 可关闭。
- ✅ **ask_user**：信息不足时弹窗让用户选择或输入，不自行猜测。
- ⬜ **嵌套 `AGENT.md`**：按当前文件路径向上发现，支持 `AGENT.override.md`。
- ⬜ **上下文压缩**：超过阈值时总结旧消息，保留技能与任务清单。
- ⬜ **技能增强**：`allowed-tools`、`!command` 预注入、`$ARGUMENTS`。
- ⬜ **后台子 Agent**：`context: fork` 形式的长任务，结果回流。

### Phase 3（后续）

- Hooks（工具前后脚本）、自动记忆整理、对 Agent 运行做可复现评测。

## 6. 已知边界

- 工具步骤只存在于当前流式回答，刷新后不恢复。
- 工具循环固定 3 轮；复杂任务可能需要更多。
- 指令链只读工作区根，未做按文件路径的嵌套发现。
