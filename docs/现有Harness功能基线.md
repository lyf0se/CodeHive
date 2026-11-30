# CodeHive 现有 Harness 功能基线与迁回清单

> **创建日期**：2026-11-30  
> **用途**：在推翻原有自建 Harness（混合了聊天工具循环与半接入 Harness v2 契约层）并重写为纯 Python 极简四层嵌入式内核之前，完整归档当前已实现的所有 Harness 能力、工具清单、API/SSE 契约与回归测试映射。  
> **使用方式**：作为新内核（`M1 → M2 → M3 → M4`）分阶段加回功能、逐项核对回归的唯一权威基线清单。

---

## 0. 重构背景与目标

### 0.1 推翻前架构痛点
1. **中央循环臃肿耦合**：原 `services/chat/tools.py`（`_run_tool_loop`）将模型调用、流式拼装、三套审批 `if/else`、Hooks、Checkpoint、Doom Loop、交付软门禁、子代理、压缩揉在一个 1100+ 行函数内，修改任意一环极易牵连全局。
2. **双架构半接入分裂**：原 `app/harness/` 中存在 16 个 Harness v2 契约/Ledger/Projection/ToolPipeline 文件，但主链路仅 `search_code` 与 `apply_patch` 半接入，审批同时存在进程内 `interactions.py` Future 与 `ApprovalStore` 两套机制。
3. **消息状态与模型历史混用**：直接往发送给模型的 `messages` 中插入 `role="system"` 运行时提醒或就地截断，存在破坏 Prompt Cache 前缀及 `assistant(tool_calls) → tool` 严格配对的风险。
4. **线性历史限制**：消息仅作为线性表维护，无法无损支持节点级树状分叉、回溯与压缩锚点重建。

### 0.2 新极简内核架构目标（已于 M1 落地）
参照 Pi 的三层分层直接融入 CodeHive 现有包体系（取消多余 `harness/` 套壳，与全局 `core/`、`ai/` 零重名）：
1. **模型传输层（`app/ai/`）**：统一 `TextBlock`/`ThinkingBlock`/`ToolCallBlock`/`ToolResultBlock` 内容块与流事件（`types.py`、`stream.py`），收口 OpenAI / Anthropic / Responses 协议、多断点 Prompt Cache 与首包前退避重试，同时保留设置测连与轻量调用的 `gateway.py`。
2. **极简核心循环（`app/agent/`）**：`loop.py` + `agent.py` + `events.py` + `pipeline.py` 实现无业务耦合的双层异步状态机（外层 `follow_up` + 内层 `tool_calls` 与 `steering` 中途打断），经 `transform_context → convert_to_llm` 隔离内部消息与 LLM 载荷，内置只读并发/写入串行屏障。
3. **Append-Only 树状会话（`app/agent/session/`）**：基于 `id + parent_id` 的只追加 JSONL 会话树，原生支持任意节点分支/回溯与 `compaction` 锚点重建。
4. **统一扩展、工具、压缩与沙箱（`app/agent/{extensions,tools,compaction,sandbox,bridge}/`）**：内核零业务硬编码；核心默认仅带 4 个基础工具（`read_file`、`write_file`、`edit_file`、`bash`），沙箱执行底座归档至 `app/agent/sandbox/`；其余高级能力逐批以标准扩展挂回。
5. **独立领域记忆子系统（`app/memory/`）**：与 `kb/`、`mcp/`、`skills/` 并列，承接分层记忆存储、提取与反思。

---

## 1. 主运行时与交互模型

| 编号 | 功能项 | 推翻前实现摘要 | 目标阶段 | 状态 |
|---|---|---|---|---|
| RT-01 | 多轮工具循环 | 最长 35 轮（`AGENT_MAX_TOOL_ROUNDS`），轮次耗尽后用 `tool_choice="none"` 强制汇总作答 | M1 | [x] |
| RT-02 | 流式思考与正文输出 | 支持 `reasoning`（`part` 事件）与正文 `delta` 增量推送，过滤 `<invoke>`/`<tool_call>` 原始标签 | M1 | [x] |
| RT-03 | 连接解绑与断线续传 | `SessionRunner` 后台运行，事件带单调 `seq`，支持 `Last-Event-ID` / `after_seq` 重连补帧 | M1 | [x] |
| RT-04 | 中途停止（Abort） | `POST /conversations/{id}/abort` 取消活跃运行并落库部分结果 | M1 | [x] |
| RT-05 | 运行中插话（Interject / Steer） | `POST /chat/interject` 往活跃循环实时插话，无活跃循环返回 409；新内核支持工具批次间打断并跳过剩余工具 | M1 | [x] |
| RT-06 | 排队续跑（Follow-Up） | 当前轮次结束时自动消费排队消息开启下一轮 Turn | M1 | [x] |
| RT-07 | 只读并发 / 写入屏障 | 同一轮多个只读工具并发执行，遇写/命令工具自动串行（新内核直接内建并升级为全只读工具并发） | M1 | [x] |
| RT-08 | 断线/异常部分回答落库 | 未正常 `done` 前流取消或异常时，保留已生成的回答与 steps 落库 | M1 | [x] |
| RT-09 | 用户消息编辑重发 / 重试 | `edited_message_id` / `retry` 清理后续历史消息并重新生成 | M1 | [x] |

---

## 2. 上下文工程与两级压缩

| 编号 | 功能项 | 推翻前实现摘要 | 目标阶段 | 状态 |
|---|---|---|---|---|
| CTX-01 | 静态系统前缀保缓存 | 固定 `SYSTEM_PROMPT` 置顶，不把动态数据插在静态系统前缀之前 | M1 | [x] |
| CTX-02 | `AGENT.md` 多级指令链 | 按 `~/.codehive/AGENT.md` → `<ws>/AGENT.override.md|AGENT.md` → `.agents/` → `.codehive/` → 聚焦路径逐级发现（总上限 32 KiB，未信任仓库仅加载全局） | M2 | [x] |
| CTX-03 | Repo Map 自动注入 | 大项目注入 ≤1,200 字符仓库地图并包不可信数据定界符 | M3 | [x] |
| CTX-04 | `@文件` 显式引用上下文 | 解析输入中的 `@path`，最多读取 3 个文件、每文件 ≤20,000 字符 | M3 | [x] |
| CTX-05 | 55% 低水位语义微裁剪 | 折叠同一文件的过期旧读取、`grep`/`list_dir`/旧报错等低价值输出，保留每个活跃文件最新读取与最近未解决报错（`<800` 字符不折叠） | M2 | [x] |
| CTX-06 | 75% 高水位交接单压缩 | 在 `assistant(tool_calls) → tool` 原子边界切分，保留最近 4 轮，早期压缩为四段式工程交接单（上限 4,800 字符，带确定性兜底）+ 新内核追加 `compaction` 树节点 | M2 | [x] |
| CTX-07 | 跨轮历史摘要（`conversations.summary`） | 最近 12 条（每条 ≤3,000 字符、总预算 16,000 字符）按原样携带，窗口外积压 ≥10 条时批量总结最多 30 条 | M3 | [x] |
| CTX-08 | 上下文用量分类统计 | `GET /conversations/{id}/context` 按类别返回 token 占用与累计 `tokens_in`/`tokens_out`（含 `cache_read_tokens`） | M2 | [x] |
| CTX-09 | 不可信数据包裹与注入扫描 | 代码片段、检索结果、网页内容、`!cmd` 输出统一包 `<untrusted>` 并扫描提示词注入特征 | M2 | [x] |

---

## 3. 内置工具清单（推翻前全量 22 工具 + 扩展能力）

### 3.1 M1 核心基础工具（4 个，已落地）
| 工具名 | 权限 | 推翻前与重构后行为说明 | 状态 |
|---|---|---|---|
| `read_file` | 只读 | 指定行范围读取工作区文件（默认最多 200 行，带行号），带路径逃逸守卫与敏感文件拦截 | [x] |
| `write_file` | 写 | 新建或整文件覆写，自动建父目录，生成统一 diff，带路径与敏感文件保护 | [x] |
| `edit_file` | 写 | 局部 Search & Replace 替换，支持四级容错匹配（`fuzzy_replace`），未匹配返回近似片段引导 | [x] |
| `bash` | 执行 | 统一收口原 `run_command` 与 `pwsh`（支持 `shell` 参数选择 bash/pwsh/cmd），走 `ExecutionService` 沙箱与风险拦截 | [x] |

### 3.2 M2 工程保障扩展（`guard_ext` / `diagnostics_ext` / `loop_guard_ext` / `compaction_ext`）
| 编号 | 工具 / 钩子能力 | 推翻前实现摘要 | 状态 |
|---|---|---|---|
| ENG-01 | 读前锁（Read-before-Write） | `edit_file`/`write_file`/`apply_patch` 前校验已读过该文件且读取后未被外部修改 | [x] |
| ENG-02 | 写前 Checkpoint 与回滚 | 每次写操作前按轮次自动打快照，支持 `GET /checkpoints` 与 `POST /checkpoints/{id}/restore` 一键还原 | [x] |
| ENG-03 | 写后 L1/LSP 实时诊断 | 写盘后自动执行 AST/JSON 语法校验 + 常驻 `LSPManager` 跨文件诊断 + 轻量 CLI Linter（ruff/eslint/pyright），Error 级别反馈直接附在 `tool_result` | [x] |
| ENG-04 | `lsp_definition` / `lsp_references` | 只读 LSP 符号定义跳转与全工作区引用查询 | [x] |
| ENG-05 | Doom Loop 熔断机制 | 同一错误指纹或验证命令连续失败 3 次、或同一工具对同一目标连错 3 次时，通过尾部 `user` `<system-reminder>` 熔断引导换路或问用户 | [x] |
| ENG-06 | 交付前测试软门禁 | 本轮改过代码但未执行检查/测试时，在结束前触发一轮提醒补跑验证（不死循环） | [x] |
| ENG-07 | 工具输出截断与溢出落盘 | 工具结果进入模型前按上限截断并做密钥正则脱敏；超长输出落盘供按需 `read_file` 回查 | [x] |

### 3.3 M3 代码知识库与测试工具（`kb_tools_ext` / `test_web_tools_ext`）
| 工具 / 能力 | 权限 | 推翻前实现摘要 | 状态 |
|---|---|---|---|
| `explore_code` | 只读 | 图谱雷达：一次返回相关符号带行号源码、调用路径与影响面（输出上限 30,000 字符，返回代码视作已读过） | [x] |
| `search_code` | 只读 | 基于活动快照的混合检索（pgvector + 关键词 + 图扩展 + 可选 rerank），带新鲜度提示 | [x] |
| `list_dir` / `glob` / `grep` | 只读 | 目录浏览、通配文件搜索、正则代码搜索（带文件数与字节上限保护） | [x] |
| `apply_patch` | 写 | 多文件结构化 Unified/Star Patch 原子落盘（可配合 `PatchOverlay` / `ApplyGate` 回滚保护） | [x] |
| `find_affected_tests` | 只读 | 沿代码依赖图推荐受改动影响的测试文件 | [x] |
| `run_tests` | 执行 | 结构化执行 pytest / Maven 测试（仅接受语言与合法相对目标），解析失败用例、源码帧与错误指纹 | [x] |
| `web_fetch` | 网络 | 抓取外部 HTTP/HTTPS 文档（带 SSRF 内网地址拦截与只读摘要） | [x] |
| 回答引用校验 | 后处理 | 落库前校验回答中的 `path:start-end`，生成 `citations` 与 `unverified_refs` | [x] |

### 3.4 M4 记忆、计划、子代理与生态（`memory_ext` / `plan_todo_ext` / `subagent_ext` / `mcp_skills_ext`）
| 工具 / 能力 | 权限 | 推翻前实现摘要 | 状态 |
|---|---|---|---|
| `todo_write` | 会话状态 | 维护最多 12 条任务清单，实时推送 `todo` SSE 事件供前端 Checklist 渲染 | [x] |
| `ask_user` | 交互 | 挂起工具循环向用户提问（最多 4 个选项或自由输入），等待前端回传 | [x] |
| `/plan` 模式与批准执行 | 模式控制 | `/plan` 时屏蔽写/执行/写记忆工具仅做调研；`POST /approve-plan` 提取 Todo 并在同会话转入执行 | [x] |
| `remember` / `search_memory` / `get_memory` | 记忆写/读 | 写入、检索紧凑索引与按 ID 取全文（Core `memory.md` + Postgres `memory_entries`） | [x] |
| 分层记忆自动化 | 生命周期 | `before_agent_start` 注入 Core 与归档索引；编辑后按文件路径召回 `constraint/bugfix/decision`；`turn_end` 启发式调度 `extract_turn` | [x] |
| `run_subagent` | 隔离只读 | `explorer` / `locator` / `verifier` 三角色并发只读子代理（4 轮、输入 ≤8k、回传 ≤6k 字符，统计压缩比） | [x] |
| MCP 桥接 | 外部工具 | 合并项目/用户 `mcp.json`，以 `server__tool` 动态注册 stdio / Streamable HTTP 工具（60 秒缓存，支持 `requireApproval`） | [x] |
| Skills 技能系统 | 斜杠命令 | 四级目录发现 `SKILL.md`，`$ARGUMENTS` 替换、`allowed-tools` 白名单、`!cmd` 展开、`context: fork` 交给子代理 | [x] |
| 项目/用户 Hooks | 拦截扩展 | 读取 `.codehive/hooks.json` 与 `~/.codehive/hooks.json`，支持 `pre_tool`（退出码 2 或 JSON block）与 `post_tool` 附注注入 | [x] |
| Git Worktree 隔离集成 | 环境隔离 | 会话绑定独立 Worktree，支持状态/Diff 查询、合入主工作区（含冲突回滚）与丢弃清理 | [x] |

---

## 4. 安全、审批与沙箱边界

| 编号 | 安全机制 | 推翻前规则 | 目标阶段 | 状态 |
|---|---|---|---|---|
| SEC-01 | 三档审批模式 | `ask`（写与常规命令询问）/ `auto`（写与常规命令免批，危险命令强制审批）/ `full`（全免批，前端二次弹窗确认） | M2 | [x] |
| SEC-02 | 会话级放行规则 | 同会话同类型常规操作支持“本会话始终允许”（`scope="session"`），危险命令与 `requireApproval` MCP 不可跳过 | M2 | [x] |
| SEC-03 | 命令风险三级分类 | `READ_ONLY`（`git status/diff`、`ruff` 等免批）、`STANDARD`（`pytest`/`npm test` 等）、`DANGEROUS`（`rm -rf`/`git push/reset/clean`/链式 shell 等） | M1/M2 | [x] |
| SEC-04 | 沙箱路由与隔离 | 经 `ExecutionService` 收口，支持 `subprocess`（`partial`）与 `Docker`（`full`，无网络、非 root、只读根、缺失 fail-closed） | M1 | [x] |
| SEC-05 | 路径守卫与敏感路径 | 禁止工作区逃逸；拦截 `.git`、`.env*`、私钥、证书、凭据文件读写与命令读取 | M1 | [x] |
| SEC-06 | 密钥脱敏 | 工具输出、日志与记忆落盘统一执行密钥正则脱敏，环境变量过滤 `KEY/TOKEN/SECRET/PASSWORD/CREDENTIAL` | M1 | [x] |
| SEC-07 | 仓库执行配置信任门 | 未信任仓库禁止加载项目级 `AGENT.md`、`.venv`/`node_modules` 本地诊断二进制与自定义执行配置 | M2 | [x] |

---

## 5. 前端与 API 契约（推翻期间必须保持兼容）

### 5.1 核心 REST 端点（`backend/app/api/chat.py`）
- `POST /workspaces/{id}/chat`（非流式问答）
- `POST /workspaces/{id}/chat/stream`（SSE 流式问答）
- `GET /workspaces/{id}/conversations/{cid}/status`（运行状态 + 挂起交互 + 会话放行规则 + 执行根）
- `GET /workspaces/{id}/conversations/{cid}/stream`（断线重连 `after_seq` / `Last-Event-ID`）
- `POST /workspaces/{id}/conversations/{cid}/approve-plan`（批准计划转执行）
- `POST /workspaces/{id}/conversations/{cid}/abort`（中断）
- `POST /workspaces/{id}/chat/interject`（运行中插话）
- `POST /workspaces/{id}/chat/interactions/{iid}`（审批/提问决策回传）
- 会话 CRUD、压缩、导出、Fork、目标、反馈、Checkpoint、Worktree 相关路由
- `GET /api/harness/streams/{stream_id}/projection/{target}` 与 `/trajectory`（供前端 `RunDetailPage` / `TrajectoryPanel` 只读查看）

### 5.2 SSE 事件契约
- `meta` · `part`（`reasoning`/`text`） · `step`（`id`, `tool`, `status`, `args`, `summary`, `diff`, `diagnostics`, `checkpoint_id`, `duration_s`, `returncode`） · `todo` · `approval` · `question` · `delta` · `persisted` · `done` · `error`

---

## 6. 分阶段迁回路线与对应回归测试

| 阶段 | 核心交付内容 | 对应待恢复旧测试集（迁移期先标记 skip，逐批解封） |
|---|---|---|
| **M1（已完成）** | 推翻旧 Harness 与 `app/agents` 散落结构；建成 `app/ai` + `app/agent`（`loop/agent/events/pipeline/session/extensions/tools/compaction/sandbox/bridge`）+ `app/memory`；接通 `/chat`、`/chat/stream`、`/interject`、`/abort`、`/interactions`、断线重连 | 新建 `test_agent_{model,loop,session_tree,extensions,core_tools,chat_bridge}.py` 全量通过；`test_chat_contract.py`、`test_chat_history.py`、`test_chat_session_runner.py`、`test_chat_stream.py`、`test_fork_conversation.py` 保持通过 |
| **M2（工程保障，已完成）** | 迁回 `guard_ext`（`ask/auto/full` 审批、写前 Checkpoint、读前锁）、`diagnostics_ext`（写后 AST+LSP+CLI 诊断、`lsp_*` 工具）、`loop_guard_ext`（Doom Loop 熔断、交付软门禁）、`compaction_ext`（55%/75% 压缩 + 上下文统计）、`AGENT.md` 指令链 | 新增 `test_agent_m2_extensions.py` 与解封的 7 个基线测试（`test_agent_ergonomics.py`、`test_approval_mode.py`、`test_tool_approval_modes.py`、`test_interactions.py`、`test_workspace_trust_gate.py`、`test_phase3_approval_plan.py`、`test_phase3_backend_integration.py`）全量通过 |
| **M3（知识库与测试，已完成）** | 迁回 `kb_tools_ext`（`explore_code`/`search_code`/`list_dir`/`glob`/`grep`/`apply_patch` 与热层同步）、`test_web_tools_ext`（`find_affected_tests`/`run_tests`/`web_fetch`）、Repo Map 与 `@文件` 注入、回答引用校验，并升级 `benchmarks/coding_eval.py` | 新增 `test_agent_m3_extensions.py` 与解封的 5 个基线测试（`test_explore_integration.py`、`test_chat_tools.py`、`test_coding_eval.py`、`test_phase1_coding_agent.py`、`test_phase2_integration.py`）全量通过 |
| **M4（记忆与生态，已完成）** | 迁回 `memory_ext`（核心/归档记忆注入、路径召回、异步提取）、`plan_todo_ext`（`/plan`、`todo_write` 与 `ask_user`）、`subagent_ext`（隔离只读子代理）、`mcp_skills_ext`（MCP、Skills、Hooks）并完成全量基线与工程评价集验收 | 新增 `test_agent_m4_extensions.py` 与解封最后 8 个基线测试（`test_memory_tools.py`、`test_memory_chat_integration.py`、`test_subagents.py`、`test_interjections.py`、`test_phase4_docker_isolation.py`、`test_phase4_gap_closures.py`、`test_phase4_integration.py`、`test_security_hardening_fixes.py`）全量通过 |
