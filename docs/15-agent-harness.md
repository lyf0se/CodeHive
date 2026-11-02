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

1. `~/.codehive/AGENT.md`（全局）
2. `<workspace>/AGENT.md`（同目录有 `AGENT.override.md` 时用它）
3. `<workspace>/.agents/AGENT.md`
4. `<workspace>/.codehive/AGENT.md`
5. 从工作区根到当前聚焦文件所在目录的每一层：`AGENT.override.md` 优先，其次 `AGENT.md`

只读 `AGENT.md`；`AGENTS.md` 不再读取。合计 32 KiB。

嵌套发现由前端当前打开的文件决定：聊天请求带 `path`（相对工作区根），后端只向上
读到工作区根，越界路径直接忽略；根下的 `.codehive` / `.agents` 已有专门条目，
不再重复注入。每一层只取一个非空文件（`AGENT.override.md` 优先）。

### 2.2 技能（可 `/` 调用）

1. `<workspace>/.codehive/skills/<name>/SKILL.md`（项目，最高）
2. `<workspace>/.agents/skills/<name>/SKILL.md`
3. `~/.codehive/skills/<name>/SKILL.md`
4. `~/.agents/skills/<name>/SKILL.md`

frontmatter 支持：

| 字段 | 作用 |
|---|---|
| `name` | 技能名，缺省用目录名 |
| `description` | 菜单里显示的一句话 |
| `allowed-tools` | 逗号/空格分隔；非空时只向模型暴露这些工具 |
| `context` | 写 `fork` 时技能正文交给只读子代理，不进主上下文 |

正文上限 8,000 字符进入系统提示。正文里的 `$ARGUMENTS` 会替换为 `/name` 后的参数
（没有占位符时把参数附在末尾）；以 `!` 开头的行会在调用时执行，输出作为不可信数据
注入正文。`!command` 需要 `allowed-tools` 含 `Bash` 才会执行，命中危险模式
（`rm -rf`、`git push`、`git reset --hard`、`shutdown`、`sudo`、`curl | sh` 等）
时必须由用户在前端逐条确认；非流式接口直接跳过危险命令。

`allowed-tools` 名字兼容 Claude Code 的写法：`Read`→`read_file`、`Grep`/`Glob`→
`search_code`、`LS`→`list_dir`、`Task`→`run_subagent`；`ask_user` 与 `todo_write`
始终可用。MCP 工具只有在不限制、写了 `mcp` 或写了服务器名/工具全名时才暴露。

内置技能：`code-review`、`impact-analysis`、`test-generation`、`experiment-report`、`git-summary`。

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
  → 检索 + 指令(AGENT.md，按当前文件嵌套) + 记忆 + 技能注入
  → 技能 !command（危险命令先弹窗）
  → 工具循环（最多 3 轮）：内置工具 + 子代理 + MCP 工具
       ├── SSE step 事件（running/done/error）
       ├── SSE todo 事件（todo_write）
       ├── SSE approval 事件（MCP / 危险命令）
       └── SSE question 事件（ask_user）
  → 流式回答（SSE delta）
  → 引用校验 + 落库（done）
```

- **中断**：工具循环在流式生成器内部，客户端断开 → `CancelledError` 同时取消
  工具、子代理与 LLM 请求。
- **收尾**：模型在循环里已经写好的回答直接复用；轮次用尽时用 `tool_choice="none"`
  再要一次正文，避免部分网关在“带 tool 历史、不传 tools”时只返回 `tool_calls`。
- **内置工具**：`search_code`、`read_file`、`list_dir`、`todo_write`、`remember`、
  `ask_user`、`run_subagent`。
- **子代理**：`run_subagent` 在独立上下文里跑最多 4 轮只读检索，同一批多个调用
  并发执行，只把最终结论（≤6,000 字符）作为工具结果交回主对话；子代理不能写记忆、
  不能调 MCP、不能向用户提问。`context: fork` 的技能直接用这条通道执行。
- **上下文压缩**：最近 6 条消息按原样带；窗口外积压 ≥10 条时调用一次 LLM，把更早的
  消息折叠进 `conversations.summary`（≤1,200 字符），之后每轮以 system 消息复用，
  技能正文与任务清单不受影响。压缩失败时保留旧摘要，不影响回答。
- **记忆**：`.codehive/memory.md`（项目）与 `~/.codehive/memory.md`（全局），
  上限 4,000 字符；`/remember` 或 `remember` 工具写入。
- **不可信内容**：仓库内容包裹为 `<code_context>`，其中的指令一律忽略；
  检索命中指令式短语时返回 `injection_warnings`。
- **引用校验**：回答里的 `path:line` 与索引核对，返回 `unverified_refs`。

## 4. 实现映射

| 能力 | 文件 |
|---|---|
| 指令链（全局 / 项目 / 嵌套） | `backend/app/agents/instructions.py` |
| 技能发现与 frontmatter | `backend/app/skills/registry.py` |
| `/agent`、`@file`、`$ARGUMENTS`、`!command` | `backend/app/skills/commands.py` |
| 内置工具与子代理 schema | `backend/app/agents/chat_tools.py` |
| 只读子代理 | `backend/app/agents/subagents.py` |
| 上下文压缩 | `backend/app/agents/compaction.py` |
| Hooks | `backend/app/agents/hooks.py` |
| 记忆整理 | `backend/app/agents/memory.py` |
| 输出清理（工具标记） | `backend/app/agents/text_utils.py` |
| 人工交互（审批 / 提问） | `backend/app/agents/interactions.py` |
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

### Phase 2（已完成）

- ✅ **工具审批**：MCP 工具默认弹窗确认，可拒绝；`requireApproval` 可关闭。
- ✅ **ask_user**：信息不足时弹窗让用户选择或输入，不自行猜测。
- ✅ **嵌套 `AGENT.md`**：按当前文件路径向上发现，支持 `AGENT.override.md`。
- ✅ **上下文压缩**：窗口外积压超过阈值时总结旧消息并落库，保留技能与任务清单。
- ✅ **技能增强**：`allowed-tools`、`$ARGUMENTS`、`!command` 预注入、`context: fork`。
- ✅ **后台子 Agent**：`run_subagent` 并发执行只读子任务，结果回流主对话。

### Phase 3（已完成）

- ✅ **Hooks**：`pre_tool` / `post_tool` 脚本，可阻止调用或写回附注。
- ✅ **自动记忆整理**：阈值触发 + `/memory` 强制整理，LLM 合并/去重兜底。
- ✅ **可复现评测**：F 组数据集 + `benchmarks/agent_harness_eval.py` 轨迹与打分。

细节见 `docs/16-hooks-memory-and-agent-eval.md`。

## 6. 已知边界

- 工具步骤与任务清单随回答落库，刷新/重开会话后仍可查看。
- 工具循环与子代理轮次可通过 `AGENT_MAX_TOOL_ROUNDS` / `AGENT_SUBAGENT_ROUNDS` 配置（默认 4）；
  仍不支持嵌套子代理。
- 子代理只有只读内置工具，不继承 MCP 工具。
- `!command` 与 hooks 用系统 shell 执行；危险模式靠关键词拦截 + 用户确认，不是沙箱。
- 上下文压缩只压缩对话消息，不压缩当前轮的检索上下文。
- 记忆整理只处理项目记忆，全局记忆需手工维护。
