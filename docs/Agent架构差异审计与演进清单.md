# Agent 架构差异审计与演进清单

> **审计日期**：2026-12-01  
> **核验更新**：2026-12-02（4 个只读子代理复核；Pi 基线更新至 `cf8c2dc`；CodeHive 基线为主工作区含未提交改动；结论见第六节）  
> **审计基线**：基于 `CodeHive`（`backend/app/ai`、`backend/app/agent`、`backend/app/skills`、`backend/app/services/chat`、`frontend/src/features/chat`）与参考多供应商 Coding Agent 架构（`Pi agent`：`packages/ai`、`packages/agent`、`packages/coding-agent`）源码级全链路只读对比。  
> **核心结论**：当前 `CodeHive` 在模型/供应商/多模态识图/双模式沙箱的主干能力已具备，但对比参考架构后，**最急需治理的是多处“已实现但割裂、半成品或含隐蔽 Bug”的链路**（尤其是会话树与数据库双写割裂、三套上下文压缩互不相通、75% 压缩死循环重触发、Responses 并发工具参数串台与 Abort 无法终止运行中子进程），其次才是高价值缺失能力（Overflow 自动恢复、工具流式输出 `onUpdate`、`read_file` 读图等）。（2026-12-02 复核：P0/P0-R/P0-S/P1-S/P2-S 批次经 35 项抽查确认落地，第一至四节所述缺陷链路已收敛；当前重心转为尚未实现的能力与第六节新增项。）

---

## 一、已实现但设计不合理 / 割裂 / 存在 Bug 的问题清单

### 1. 会话树（`SessionTree`）与 Postgres 彻底割裂（最严重架构割裂）

- **主链路只写不读，且漏记用户消息**
  - **现状**：`backend/app/agent/bridge/chat_adapter.py`（L162-163、L279-306）每次对话都从 Postgres 线性读取历史记录，并以 `initial_messages=initial_msgs, persist_user_to_session=False` 传给 `backend/app/agent/agent.py`（L129-138）的 `AgentRuntime.prompt()`。
  - **问题**：`SessionTree.build_messages()` 在聊天主链路中从未被读取；JSONL 文件只通过 `on_append_message` 写入了 `assistant` 与 `tool_result`，根本不记录 `user` 消息，沦为“只写不读的残缺旁路日志”。
- **内存与磁盘失步**
  - **现状**：`backend/app/agent/agent.py`（L199、L216）写入 `model_change` / `thinking_level_change`，以及 `backend/app/agent/extensions/builtin/compaction_ext.py`（L332）写入 `compaction` 锚点时，直接调用内存 `session.append(...)` / `ctx.session.append_compaction(...)`。
  - **问题**：绕过了 `JsonlSessionStore`，这些树节点从未真正落盘到 `.jsonl` 文件。
- **Fork 与编辑/重发违背 Append-Only 无损回溯设计**
  - **现状**：`backend/app/api/chat.py`（L409-421）与 `backend/app/services/chat/fork.py`（L18-70）只把 Postgres `Message` 行线性复制成新 `Conversation` 并清空摘要；编辑与重新生成在 `backend/app/services/chat/prepare.py`（L122-148、L310）执行破坏性 `DELETE FROM messages`。
  - **问题**：无法同文件分支切换，也无法无损保留编辑/重发前的历史分支。

### 2. 三套 Compaction（上下文压缩）并存打架 + 循环内死循环重触发 Bug

- **三套压缩机制互不相通**
  1. `backend/app/services/chat/prepare.py`（L192-225）+ `backend/app/agent/compaction/compaction.py`（L47-66）：按 Postgres 消息条数（`COMPACT_TRIGGER=10`）调用 LLM 写 `conversations.summary`；
  2. `backend/app/services/chat/extras.py`（L24-91）：`/compact` 路由另起一套 12k 字符截断的 `COMPACT_SYSTEM` 调 LLM 覆写 `conversations.summary`；
  3. `backend/app/agent/extensions/builtin/compaction_ext.py`（L209-344）：Agent 循环内自动压缩**根本未调用 LLM**，仅靠 `build_deterministic_handoff` 硬编码拼装前 3 条用户话术、读写路径与最近 5 条报错首行。
- **75% 压缩每轮重复触发并污染会话树（严重 Bug）**
  - **现状**：`backend/app/agent/loop.py`（L255）只把 `transform_context` 的返回结果赋给了临时变量 `ctx_messages`，**未写回主列表 `messages`**。
  - **问题**：一旦 `messages` 超过 75% 上下文水位，后续工具循环的每一轮都会反复命中 `compact_messages_if_needed`（`compaction_ext.py` L300-343）并重复写入 `compaction` 节点。
- **55% 微裁剪持续打穿中段 KV Cache**
  - **现状**：`mask_stale_tool_observations`（`compaction_ext.py` L98-188）每轮滑动折叠早于最近 2 轮的 `tool_result`。
  - **问题**：导致送入模型的历史消息前缀每轮都在变化，使服务端的 Prompt Cache 持续失效。

### 3. Prompt Caching 与跨模型思维链清洗存在实操漏洞

- **摘要拼接破坏顶层 System Prompt 缓存**
  - **现状**：`backend/app/services/chat/prepare.py`（L223-224）把 `conversation.summary` 包装成 `role="system"`（`compaction.py` L69-73），`chat_adapter.py`（L79-87）随后将所有 `role="system"` 拼进顶层 `system_prompt`。
  - **问题**：只要摘要发生一次更新，整个顶层系统提示的 Prompt Cache 立即全部失效；参考实现严格将 `compactionSummary` / `branchSummary` 作为普通 `user` 消息置于对话流中。
- **历史缓存断点位置不佳且忽略模型能力开关**
  - **现状**：`backend/app/agent/pipeline.py`（L200-203）将 `cache_breakpoint=True` 打在 `out[-2]`（倒数第二条）；`backend/app/ai/stream.py`（L409）调用 `_to_anthropic_messages(messages)` 时未传入 `use_cache`。
  - **问题**：`out[-2]` 导致首轮无断点、工具循环刚产出的大体积 `tool_result` 未被缓存（多结果合并时断点还会落到消息中间块），不如打在最后一条含 `tool_result` 的 `user` 末尾 block；同时即便模型声明 `supports_prompt_cache=False`，Anthropic 请求仍会带出 `cache_control`。
- **跨 Provider 思维链清洗存在盲区**
  - **现状**：`backend/app/agent/pipeline.py`（L112-117）依赖 `msg.metadata["provider"]` 与 `"model"` 判定是否跨模型/跨供应商切换；但 `backend/app/ai/stream.py`（L1019-1022）写回 assistant 消息的 `metadata` 时只写了 `"model"`，**漏写了 `"provider"`**。
  - **问题**：同名模型在不同供应商之间切换时，`msg_provider != norm_target_provider` 无法正确识别跨源切换并剥离思考签名；同时 `pipeline.py` 未整条过滤 `stop_reason in ("error", "aborted")` 的残缺 assistant 消息，且 Anthropic 无 signature 的思考块被直接丢弃而非降级为纯文本。

### 4. AI 协议层双轨分裂、参数串台与鉴权/元数据隐患

- **双轨协议栈严重分裂**
  - **现状**：Agent 主循环走 `backend/app/ai/stream.py`（`HttpModelProvider`），而压缩/记忆/测试生成/设置探测走 `backend/app/ai/gateway.py` + `backend/app/ai/protocols.py`（`LLMGateway`）。
  - **问题**：后一套不支持图片块、`thinking` 参数、缓存 Token 统计，且 `protocols.py`（L264-300）丢弃 Anthropic `content_block_start` / `input_json_delta`（导致 Anthropic 协议下无法通过 `gateway` 流式调用工具）；`gateway.py`（L174-184）也不读取 `live_models_cache` 与预设列表。
- **Responses 协议多工具并发参数串台（Bug）**
  - **现状**：`backend/app/ai/stream.py`（L911-920）处理 `response.function_call_arguments.delta` 时硬取 `call_idx = max(tool_buffers)`，未按 `item_id` / `output_index` 路由。
  - **问题**：上游在 Responses 协议下并发输出多个工具调用时，增量参数会错写进最后一个工具缓冲区。
- **Adaptive Thinking 粒度放错层级**
  - **现状**：`backend/app/ai/catalog.py`（L413）将 `force_adaptive_thinking=True` 配在 Provider 级而非 Model 级。
  - **问题**：`anthropic` 供应商下的非自适应旧模型也会被强制下发 `thinking: {"type": "adaptive"}`（`stream.py` L403、L418）。
- **定价、上下文窗口与空鉴权头瑕疵**
  - `backend/app/ai/capabilities.py`（L134-153）：`parse_model_pricing()` 用 `or` 链取值，显式免费价 `0.0` 会被当成 falsy 穿透；且缺乏 per-token 与 per-million-token 单位归一。
  - `backend/app/ai/registry.py`（L294-305）：profile 模型优先取静态 `pm.context_tokens` 而忽略实时目录 `live_ctx`，与同文件 L217-234、L412-422 优先 `live_ctx` 矛盾。
  - `backend/app/ai/stream.py`（L504、L564）：在 `NoAuthProvider` 返回空字典时，基础请求头仍残留 `"Authorization": "Bearer "` 空字符串头。
- **OAuth 认证仅为占位空壳**
  - **现状**：`backend/app/ai/credentials.py`（L67-148）实现了 `OAuthTokenProvider` 并尝试读取 `config.llm_oauth_token` / `llm_oauth_refresher`，但 `AIConfig`（`runtime.py` L286-320）与 `AISettings`（`models/ai_settings.py` L12-50）并无这些字段，全仓也没有 PKCE 登录或刷新注入。选 `oauth` 实际仍把静态 `llm_api_key` 当 Bearer 发送。

### 5. 工具执行、Abort 中断与前后端队列断层

- **Abort 中断无法立刻杀掉运行中的子进程**
  - **现状**：`backend/app/agent/sandbox/sandbox.py`（L458-460）在 `asyncio.to_thread(_execute)` 内阻塞执行 `proc.communicate(timeout=timeout_s)`，`ExecutionRequest`（`backend/app/agent/sandbox/execution.py` L160-173）未接入 `abort_event`。
  - **问题**：用户在前端点停止时，`abort_run` 只取消协程等待，工作线程内的命令或 Docker 容器会继续僵跑到超时（最长 300 秒）。
- **大图未缩放易触发上游 400**
  - **现状**：`backend/app/services/chat/attachments.py`（L35、L78-79）允许上传最高 `10 MB` 原图（base64 后约 `13.3 MB`）并原样发送，且 `stream.py`（L322）固定按 `1024` tokens 估算图片大小。
  - **问题**：超过 Anthropic 等上游 `5 MB` 单图限制时未自动缩放压图，直发必报 400。
- **`read_file` 截断标志失真 & `hooks.json` 污染输出 JSON**
  - `backend/app/agent/tools/core_tools.py`（L121-148）：`read_file` 硬切 `24000` 字符，但仅按行数判定 `truncated`，触发字符截断且未到末尾行外时仍可能返回 `truncated: False`，且缺少明确的续读偏移指引。
  - `backend/app/agent/extensions/builtin/mcp_skills_ext.py`（L165-191）：`pre_tool` 把 `hook_notes` 写入 `ctx.state` 后全仓无任何消费点；`post_tool` 直接把 `[hook_notes]` 拼接到输出字符串末尾，会破坏工具原本的合法 JSON 返回体。
- **`follow_up` 空转、停止误清队列与 Skills 命名冲突**
  - 后端 `backend/app/agent/bridge/session_runner.py`（L165-171）与 `agent.py`（L90-94）已实现 `follow_up_run`，但 `backend/app/api/chat.py` 无对应路由；前端 `frontend/src/features/chat/useChatSession.ts`（L844-870）另用 `localStorage` 串行队列，刷新/切端即失联，且点击停止 `stopAll`（L235-238）会误清空全部排队消息。
  - `backend/app/skills/commands.py`（L56-66）直接使用 `/<name>` 触发技能，与内置 `/plan`、`/memory`、`/todos` 等硬编码分支（`prepare.py` L341-380）冲突，重名技能会被静默遮蔽且无诊断日志。

---

## 二、对比 Pi 尚未实现的功能清单

### （A）高价值核心能力（直接影响 Coding Agent 稳定性与日常体验）

| # | 缺失能力 | CodeHive 现状 | Pi 参考实现思路 |
|---|---|---|---|
| 1 | **Context Overflow 自动检测 → 压缩 → 重试闭环** | `loop.py:286-295` 遇到 `StreamError` 直接报错终止；`stream.py:311-344` 仅在发送前按 `chars // 4` 粗略截断 `max_tokens` | `overflow.ts` 覆盖 26 条供应商超窗/长度报错正则与静默超窗判定；`agent-session.ts` 捕获后以 append-only `context_edit` 剔除失败尝试、触发 LLM 压缩并续跑，并支持 length-stop 恢复（`cf8c2dc` 复核） |
| 2 | **`length` 截断工具调用保护 + 流式 JSON 修复** | `stream.py:989-993` 对损坏参数静默回退 `{}` 并照常执行工具 | `agent-loop.ts` 在 `stopReason === "length"` 时直接拒绝对残缺参数的工具执行；`streaming-json.ts` 负责增量流式解析，`json-parse.ts` 负责修复与最终解析（`cf8c2dc` 复核） |
| 3 | **可中断的会话级 Auto-Retry 与事件推送** | 仅 `stream.py:740-779` 做最多 2 次 pre-stream 重试，mid-stream 断流不重连、`asyncio.sleep` 不可打断、所有 429 一视同仁 | 区分可重试限流 vs 不可重试配额/账单错误，支持 `retry-after-ms` / jitter / 60s 上限与可打断等待；断流恢复为 **turn 级重跑**（剔除失败响应后 `agent.continue()`），非 SSE 流内续传（`cf8c2dc` 复核） |
| 4 | **`bash` / `run_tests` 运行中实时流式输出（`onUpdate`）** | `events.py:56-60` 虽定义了 `ToolExecutionUpdateEvent`，但工具、循环和 SSE 均未打通，必须等命令跑完才回传输出 | `bash.ts` 按 100ms 节流将子进程增量输出通过 `onUpdate` 实时推送给前端展示 |
| 5 | **`read_file` 读取工作区图片并传给视觉模型** | `ai/types.py:56-64` 的 `ToolResultBlock.content` 仅为 `str`；`core_tools.py:107-109` 遇图片直接拒读 | `read.ts` 自动识别图片文件并缩放编码，通过多模态工具结果传给视觉模型（非视觉模型自动降级提示） |
| 6 | **图片自动缩放与压缩（防超限）** | 前端 `useChatSession.ts` 已做 >2000px / >3.5MB 的 Canvas 等比缩放与 JPEG 压缩，`stream.py` 对 Anthropic 5MB 拦截并按字节估算 Token；但后端无服务端缩放、GIF 跳过压缩、无 PDF，直传后端仍可提交 10MB 原图（`cf8c2dc` 复核） | `image-process.ts` 自动缩放到 `<=2000×2000`、`<=4.5MB` base64 并补充坐标缩放说明 |
| 7 | **Token 预算切分 + 大 Turn 分裂 + 增量摘要 Compaction** | 按轮数切分（`keep_recent_rounds=4`，超限回退到 2/1 轮），超大单 Turn 直接放弃压缩；已有 LLM 增量摘要与确定性文件/报错清单；缺 `keepRecentTokens` 反向切分、单 Turn 分裂、结构化跨压缩 `fileOps` 与自定义压缩指令（`cf8c2dc` 复核） | 按 `keepRecentTokens` 反向寻切点，支持单 Turn 中间分裂前缀摘要、跨压缩累积 `readFiles`/`modifiedFiles` 与自定义压缩指令 |
| 8 | **Skills 渐进加载 & 独立 Prompt Templates** | `prepare.py` 仅用户输入 `/skill` 时注入正文；已有 `list_skills` 工具可按需发现技能，但无 `<available_skills>` 系统提示索引；模板仅支持 `$ARGUMENTS`（`cf8c2dc` 复核） | 在 System Prompt 暴露 `<available_skills>`（名称/描述/路径）由模型按需 `read`；独立 `prompts/*.md` 支持 `$1`、`$@`、`${1:-default}`，另支持 `${@:-default}`、`${ARGUMENTS:-default}` 与 `:start:length` 切片（`cf8c2dc` 复核） |
| 9 | **工具参数 JSON Schema 校验 + 类型强转与纠偏回传** | `loop.py:103-135` 直接将 `active_call.arguments` 透传给 `tool_def.execute()`，仅靠工具内零散 `str()/int()` 兜底 | 编译缓存校验 Schema、原始/嵌套/联合类型强转（Coercion），并在执行前拦截且以可读字段路径报错的 `toolResult(isError=true)` 回传模型自纠 |
| 10 | **Agent 队列消费模式（`QueueMode`）与轮间热切（`prepareNextTurn` / `finishTurn`）** | `loop.py` 固定全量排空 `steering`/`follow_up` 队列；`agent.py` 在 `prompt()` 入口锁定模型与思考级别 | 支持 `steeringMode`/`followUpMode` 独立配置 `one-at-a-time`（逐条消费）或 `all`（批量排空）；`prepareNextTurn` 轮间热切，`shouldStopAfterTurn` 已由 `finishTurn`（返回 end/continue）取代，并新增 `prepareRequest` 每请求钩子（`cf8c2dc` 复核） |
| 11 | **多维成本核算（阶梯定价 / 1h 缓存写倍率 / `service_tier`）与全链路费用落库** | `capabilities.py` 仅有单一线性单价（无阶梯 / 1h 倍率 / `service_tier`）；会话级已累加 `cache_read_tokens` 与 `cost_usd`（`context_stats`），但消息级未落库，`usage_service.py` 只聚合输入/输出 Token（`cf8c2dc` 复核） | 支持长上下文阶梯定价 `cost.tiers`、1h 缓存写 2× 计费与 `service_tier`（fast/flex/priority），并将每条消息真实成本明细落库统计 |
| 12 | **出站网络治理（代理 / 流式空闲超时 / 自定义请求头）与孤立 Unicode 代理对清洗** | `ai/http.py` 硬编码 120s 全局超时；无显式代理开关/自定义 Header 配置（`httpx` 默认 `trust_env=True`，环境变量代理隐式生效）；`stream.py` 未清洗孤立 UTF-16 Surrogates（`cf8c2dc` 复核） | 支持 `HTTP_PROXY`/`HTTPS_PROXY`、可配置流式空闲超时与自定义请求头；各协议发送前统一清洗孤立代理字符防上游报 400 |
| 13 | **`grep` 流式早停（达上限即杀子进程）与 `bash` 实时滚动落盘** | `rg` 超时杀进程已实现，但无流式早停（等全部输出后再截断）；`bash` 结束后把超限输出写入 `.codehive/cache/cmd_logs/*.log` 并返回 `log_path`，非实时滚动，字段名非 `fullOutputPath`，且 `core_tools` 仍有二次硬切片（`cf8c2dc` 复核） | 流式逐行解析 `rg --json` 命中 `matchLimit` 或取消即刻杀进程；`bash` 超阈值自动流式写入临时日志文件并在截断尾注返回 `fullOutputPath` |
| 14 | **用户直连 Shell（`!` / `!!`）与高频交互增强（模型白名单轮换 / 输入历史上下翻）** | `prepare.py` 仅识别 `/` 命令；`ComposerSeat.tsx`/`shortcuts.ts` 无模型快捷轮换与输入框 `ArrowUp`/`ArrowDown` 历史回溯 | 支持 `!cmd`（执行并带入上下文）与 `!!cmd`（仅执行不入上下文）、白名单 `enabledModels` 快捷键快速轮换与编辑器输入历史回溯 |
| 15 | **分层指令兼容（`AGENTS.md`/`CLAUDE.md` + `SYSTEM.md`/`APPEND_SYSTEM.md`）与项目级 `settings.json`** | `instructions.py` 仅识别单数 `AGENT.md`/`AGENT.override.md`，无系统提示覆写文件与仓库级 `settings.json` 分层合并 | 发现祖先目录 `AGENTS.md`/`CLAUDE.md`，支持 `SYSTEM.md` 替换/`APPEND_SYSTEM.md` 追加系统提示，并实现全局 + 项目级 `settings.json` 分层合并 |

### （B）中长期进阶与架构取舍项

| # | 缺失能力 | CodeHive 现状 | 说明与取舍建议 |
|---|---|---|---|
| 16 | **树状分支导航 UI（`/tree`）与分支摘要（`branch_summary`）** | `session/tree.py` 已有 `SessionTree` 存储与恢复能力，但尚无 `branch_summary` 生成、`/tree` 切换 API 与前端 UI | 待补齐分支导航 UI 与切换时可选的 LLM 分支摘要 |
| 17 | **`edit_file` 单次多块原子编辑 + 文件写锁 + Unicode/BOM 归一** | `core_tools.py` 仅支持单次单块替换，无文件级串行写队列和 BOM/智能引号容错 | 可防止多并发工具误写冲突及大模型引号/破折号微差导致的编辑失败 |
| 18 | **OpenAI Responses 加密推理回放 & Anthropic `redacted_thinking` / 1h TTL** | `_to_responses_input` 丢弃思考项；未请求 `reasoning.summary` 与 `reasoning.encrypted_content`；无 `ttl: "1h"` | 若高频使用官方 Anthropic 或 Codex/Responses 推理模型，建议补齐以保持长对话推理连贯性与缓存命中 |
| 19 | **用户自定义动态扩展加载与热重载（`/reload`、`appendEntry`）** | `extensions/builtin/__init__.py` 硬编码 10 个内置扩展；`ExtensionAPI` 只有 `on` 与 `register_tool` | 适合开放插件生态阶段再引入 |
| 20 | **真实 OAuth PKCE / Device Code 登录与文件锁自动续期** | 已有 `OAuthTokenProvider`（含并发安全刷新）与 `AIConfig` OAuth 运行时字段，但无 PKCE / Device Code 登录、无令牌持久化与文件锁续期，`oauth` 模式仍回退静态 API Key（`cf8c2dc` 复核） | 若无需接入 Claude Pro / ChatGPT Plus / Copilot 订阅账号，可暂保持 API Key / 网关模式 |
| 21 | **更多原生协议（Gemini / Vertex / Bedrock / Azure）** | 仅支持 `openai` / `responses` / `anthropic` | 日常以 OpenAI 兼容网关（如本地 `3425` 网关）为主时优先级最低 |
| 22 | **会话 Header v3 版本迁移、节点书签（`label`）、命名节点（`session_info`）与交互式 HTML 导出** | `session/store.py` 与 `tree.py` 无版本 Header/迁移机制、无 `label`/`session_info` 节点；`extras.py` 导出仅支持 `md`/`json` | 适合长生命周期离线会话审计与分享（自包含树状侧栏 HTML）阶段引入 |
| 23 | **无头运行模式（Print `-p` / JSON 事件流 / JSON-RPC 进程模式）、独立守护服务与嵌入式 SDK** | 强绑定 FastAPI + Postgres Web 架构（`api/chat.py`），无 CLI 无头模式、JSON-RPC 协议与嵌入式 Python SDK | 适合需要 CI/脚本调用或 IDE 插件嵌入 CodeHive 内核时补充 |
| 24 | **约束采样（Strict JSON Schema / Grammar）与延迟工具定义加载（Deferred Tools）** | `gateway.py:332` 仅非 Agent 网关有基础 `response_format: json_object`，`stream.py` 与 `tools/base.py` 不支持 `strict`/Grammar 与延迟工具加载 | 适合大规模动态工具注册且要求 100% 前缀缓存命中率时引入 |
| 25 | **包管理器生态（npm/git 扩展/技能包安装）与扩展 UI 声明式槽位（Footer / Status / Widget）** | 无外部扩展/技能包管理器；`ui_bridge.py` 仅支持请求-响应交互卡片，无声明式状态栏/Footer/行内 Widget 槽位 | 适合开放三方插件市场阶段推进 |

---

## 三、建议分批演进路线

### 批次 P0：立即可修的 Bug 与运行隐患（投入小、收益最高 · 已于 2026-12-01 全部完成）
- [x] 修复 [loop.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/loop.py#L255) 75% 上下文压缩结果未写回 `messages` 导致每轮死循环重触发的问题
- [x] 修复 [stream.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/ai/stream.py#L911-L920) Responses 协议并发工具参数硬取 `max(tool_buffers)` 串台问题（改按 `item_id`/`output_index` 路由）
- [x] 修复 [stream.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/ai/stream.py#L1019-L1022) 写回 `metadata` 漏写 `"provider"` 导致跨供应商思考签名未清洗的问题
- [x] 修复 [stream.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/ai/stream.py#L409) 漏传 `use_cache` 以及无认证模式残留空 `"Authorization": "Bearer "` 头
- [x] 修复 [capabilities.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/ai/capabilities.py#L134-L153) `0.0` 免费价格穿透问题与 [registry.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/ai/registry.py#L294-L305) `live_ctx` 优先级矛盾
- [x] 修复 [catalog.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/ai/catalog.py#L413) 将 `force_adaptive_thinking` 从供应商级下沉到具体自适应模型级（实际仅 `claude-opus-4-6` 开启；仓内无 `claude-sonnet-4-6` 预设，2026-12-02 复核）
- [x] 修复 [sandbox.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/sandbox/sandbox.py#L458-L460) / [execution.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/sandbox/execution.py#L160-L173) 接入 `abort_event`，确保点击停止能立刻终止宿主机子进程与容器
- [x] 修复 [core_tools.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/tools/core_tools.py#L121-L148) 字符截断后 `truncated` 误报 `False`，以及 [mcp_skills_ext.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/extensions/builtin/mcp_skills_ext.py#L165-L191) `hook_notes` 破坏工具返回 JSON 的问题

### 批次 P0-R：二次深度复查发现的 9 项前后衔接与边界 Bug（已于 2026-12-01 全部修复并回归验证）
- [x] 修复 `follow_up` 全链路跨 Turn 覆盖落库、DB 时间戳倒挂及前端气泡位置与流式目标错位（[events.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/events.py)、[loop.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/loop.py)、[session_runner.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/bridge/session_runner.py)、[persist.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/services/chat/persist.py)、[chat_adapter.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/bridge/chat_adapter.py)、[api.ts](file:///d:/Develop/Code%20project/agent_develop/CodeHive/frontend/src/lib/api.ts)、[useChatSession.ts](file:///d:/Develop/Code%20project/agent_develop/CodeHive/frontend/src/features/chat/useChatSession.ts)）
- [x] 修复 `session_runner` 构建运行时忽略会话级模型配置且计费口径错配的问题（[chat_adapter.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/bridge/chat_adapter.py)）
- [x] 修复 JSONL 会话树缺失 DB `message_id` 导致分叉截断丢树、手动压缩锚点错位、编辑历史未分支以及分叉新会话 ID 未重映射的问题（[tree.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/session/tree.py)、[persist.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/services/chat/persist.py)、[chat_adapter.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/bridge/chat_adapter.py)、[fork.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/services/chat/fork.py)、[extras.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/services/chat/extras.py)）
- [x] 修复 `SessionTree` 编辑首条消息回退根分支误回填 `db_history` 与失败重发产生孤立重复 `user` 节点的问题（[chat_adapter.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/bridge/chat_adapter.py)）
- [x] 修复 [core_tools.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/tools/core_tools.py) `_exec_read_file` 单行超 24,000 字符截断条件不可达的死代码 Bug
- [x] 修复 [sandbox.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/sandbox/sandbox.py) `_execute_cancellable` 大 `stdin` 同步写入引发的双管道死锁（改为与 stdout/stderr 并发的异步写线程）
- [x] 修复 [loop.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/loop.py) 最大轮次强制汇总漏回写压缩标志且静默吞掉 `StreamError` 的问题
- [x] 修复 [stream.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/ai/stream.py) 能力解析漏传 `catalog_adaptive_thinking` / 跨角色错套主模型限制，以及 [agent.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/agent.py) 上下文窗口未从 `provider.context_window("chat")` 动态读取的问题
- [x] 修复 [useChatSession.ts](file:///d:/Develop/Code%20project/agent_develop/CodeHive/frontend/src/features/chat/useChatSession.ts) `queuePaused` 在新建会话、切换会话与切换工作区时未重置导致队列冻结的问题

### 批次 P1：核心稳定性与交互体验跃升
- [x] 收敛压缩提示词（`/compact` 与 75% 压缩统一复用 `compaction.summarize()`、摘要转 `user` 消息避免打穿顶层 System Prompt 缓存、移除 55% 每轮滑动折叠微裁剪，并优化缓存断点到末尾 `user`/`tool` 块）
- [ ] 补齐 Compaction Token 预算切分（`keepRecentTokens`）、大 Turn 分裂与跨压缩 `fileOps` 累积
- [ ] 补齐 Context Overflow 响应识别 → 自动压缩 → 续跑闭环，以及 `length` 截断工具调用拒执保护与断流/错误可中断退避重试（Pi 为 turn 级重跑，非 SSE 流内续传）
- [ ] 统一 [gateway.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/ai/gateway.py) 与 [stream.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/ai/stream.py) 双轨协议栈（注：2026-12-01 已补齐 `protocols.py` Anthropic 工具流解析及 `gateway.capabilities_for()` 与实时目录对齐，待后续彻底合并单轨）
- [ ] 打通 `ToolExecutionUpdateEvent`（`bash` / `run_tests` 命令行执行过程实时流式输出到前端）
- [x] 上传大图自动等比压缩（前端 `useChatSession.ts` >2000px / >3.5MB Canvas 缩放 + 后端 `stream.py` Anthropic 5MB 体积拦截与按字节估算 Token）
- [ ] 打通 `ToolResultBlock` 多模态支持 + `read_file` 读取工作区图片（以及 PDF 支持）
- [x] 贯通前后端 `follow_up` 运行中队列接口（新增 `POST /chat/follow-up`，并在 `stopAll` 停止时保留用户未发送队列）
- [ ] 补齐工具参数 JSON Schema 校验 + 类型强转（Coercion）与错误纠偏回传
- [ ] 支持 Agent `steeringMode` / `followUpMode` 队列消费模式与 `turn_end` 后轮间热切（`prepareNextTurn` / `finishTurn`；`shouldStopAfterTurn` 已由 `finishTurn` 取代）
- [ ] 补齐阶梯上下文定价 / 1h 缓存写倍率 / `service_tier` 与消息级缓存/费用明细落库统计
- [ ] 补齐出站代理、流式空闲超时、自定义请求头配置及发送前孤立 Unicode 代理对清洗
- [ ] 补齐 `grep` 流式命中上限早停与 `bash` 超阈值滚动写入临时日志文件（返回 `fullOutputPath`）
- [ ] 支持 `!` / `!!` 用户直连 Shell、模型白名单快捷键轮换与输入框 `ArrowUp`/`ArrowDown` 历史回溯
- [ ] 兼容多工具通用指令文件（`AGENTS.md`/`CLAUDE.md`、`SYSTEM.md`/`APPEND_SYSTEM.md`）与项目级 `settings.json` 分层配置

### 批次 P2：架构收口与扩展生态
- [x] 打通 `SessionTree` 单一上下文源与全节点落盘（`user` / `model_change` / `thinking_level_change` / `compaction` 统一落盘，聊天主链路改由 `SessionTree.build_messages()` 恢复，编辑/重发在树上开无损新分支，`/fork` 同步派生 JSONL 分支）
- [ ] 补齐树状会话前端导航 UI（`/tree`）与 LLM `branch_summary` 生成
- [x] Skills 新增 `/skill:<name>` 隔离命名空间与重名内置命令告警诊断（`shadowed_by_builtin`）
- [ ] 实现 Skills 渐进加载（`<available_skills>` 索引）与独立 Prompt Templates（`$1` / `$@` / `${1:-default}`）
- [ ] 补齐 `edit_file` 多块原子编辑（`edits[]`）+ 文件级写锁 + BOM / 智能引号归一
- [ ] 按需补齐 OpenAI Responses 加密推理回放、Anthropic `redacted_thinking` / 1h TTL、动态外部扩展与 OAuth PKCE 登录
- [ ] 按需补齐会话 Header v3 版本迁移、节点书签（`label`）、命名节点（`session_info`）与交互式 HTML 导出
- [x] 按需补齐无头运行模式（`-p` / JSON 事件流 / JSON-RPC）、独立守护进程与嵌入式 Python SDK
- [x] 按需补齐约束采样（Strict JSON Schema / Grammar）与延迟工具定义加载（Deferred Tools）
- [x] 按需补齐扩展/技能包管理器（npm/git 安装）与声明式 UI 状态槽位（Footer / Status / Widget）

---

## 四、全栈代码审查修复归档（2026-12-02 · P0-S / P1-S / P2-S）

> 基于对后端与前端全链路的深度只读复核，结合实码核查结论，分 4 个波次完成全部 P0 / P1 / P2 缺陷修复，并补充专项自动化回归测试（后端 [test_fullstack_audit_fixes.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/tests/test_fullstack_audit_fixes.py)、前端 [AuditFixes.test.tsx](file:///d:/Develop/Code%20project/agent_develop/CodeHive/frontend/src/features/chat/AuditFixes.test.tsx)）。

### 批次 P0-S：最高优先级缺陷与 3 项升级安全/稳定性 P1（Wave 1）
- [x] **历史图片回填死条件**：修复 [chat_adapter.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/bridge/chat_adapter.py) `_hydrate_session_images`，直接检测空 `data` 且含 `attachment_id` 的 `ImageBlock` 并回填 Base64。
- [x] **AI 流式协议健壮性与 Anthropic 预算窗口**：[stream.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/ai/stream.py) 将凭证/组包纳入 `AppError -> StreamError`、收敛非自适应思考预算至已裁剪 `max_tokens` 内、处理 Anthropic/Responses 错误与 `response.incomplete` 帧；[model_directory.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/ai/model_directory.py) 与 [registry.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/ai/registry.py) 修正 8K 窗口误猜并提取权威实时限制。
- [x] **LLMGateway 与非流式协议解析**：[gateway.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/ai/gateway.py) 按协议隔离 `json_mode` 参数；[protocols.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/ai/protocols.py) 修复 Responses `output[]` 文本翻倍及 Anthropic 工具转换/缓存统计。
- [x] **上下文压缩完整闭环**：[compaction.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/compaction/compaction.py) 摘要补充 `tool_results()`；[tree.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/session/tree.py) 补齐 `compaction` metadata；[compaction_ext.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/extensions/builtin/compaction_ext.py) 修复 `first_kept_entry_id` 避开孤立结果节点、向 LLM 传递未 mask 原消息，以及降级轮数与冷却阈值防 75% 压缩死循环。
- [x] **并发、安全与 API 红线**：[ui_bridge.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/extensions/ui_bridge.py) 按 `conversation_id` 隔离 emitter；[checkpoint_service.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/services/checkpoint_service.py) 校检检查点 ID 防目录穿越；[commands.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/skills/commands.py) 对 `@file` 接入敏感路径与密钥脱敏阻断 `@backend/.env` 等；[guard_ext.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/extensions/builtin/guard_ext.py)/[core_tools.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/tools/core_tools.py)/[loop.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/loop.py) 贯通危险命令一次性审批豁免及防泄漏；[api/chat.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/api/chat.py) 防重入并发与 `approve_plan` 透传 `require_isolation`/`terminal_shell`。
- [x] **前端核心与升级安全项**：[InteractionCards.tsx](file:///d:/Develop/Code%20project/agent_develop/CodeHive/frontend/src/features/chat/InteractionCards.tsx) 修复按钮聚焦按 Enter 误批与弹窗 Esc 冲突；[useChatSession.ts](file:///d:/Develop/Code%20project/agent_develop/CodeHive/frontend/src/features/chat/useChatSession.ts)/[AiPanel.tsx](file:///d:/Develop/Code%20project/agent_develop/CodeHive/frontend/src/features/chat/AiPanel.tsx)/[session_runner.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/bridge/session_runner.py) 修复 queryKey 错配、活跃 Turn 断线增量重连与完成去重；[AppShell.tsx](file:///d:/Develop/Code%20project/agent_develop/CodeHive/frontend/src/components/layout/AppShell.tsx)/[AiSettingsPanel.tsx](file:///d:/Develop/Code%20project/agent_develop/CodeHive/frontend/src/features/settings/AiSettingsPanel.tsx)/[ModelDirectorySection.tsx](file:///d:/Develop/Code%20project/agent_develop/CodeHive/frontend/src/features/settings/ModelDirectorySection.tsx)/[ComposerSeat.tsx](file:///d:/Develop/Code%20project/agent_develop/CodeHive/frontend/src/features/chat/seats/ComposerSeat.tsx) 补齐指令派发、自定义表单保活、草稿改名及目标模型默认思考强度联动。

### 批次 P1-S：全栈重点功能与边界修复（Wave 2 + Wave 3）
- [x] **后端 AI 与循环管道（Wave 2A）**：三协议 `input_tokens` 扣除 `cache_read_tokens`（Agent 主链路 `stream.py` 已统一；非 Agent 网关 `protocols.py` 的 OpenAI 非流式仍用 `prompt_tokens` 原值，待双轨合并补齐，2026-12-02 复核）、Anthropic 多索引思考块/工具流式拼装与 `user` 首条规范化、[agent.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/agent.py) 主对话角色模型路由与原工作区信任判断、[loop.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/loop.py) 末轮强汇总与中止事件成对发送、[pipeline.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/pipeline.py) 空 ID 防碰撞与穿插消息配对。
- [x] **安全、多 Turn 桥接与运行器（Wave 2B）**：[execution.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/sandbox/execution.py) 补充 `<` 输入重定向检测；[approval.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/extensions/builtin/approval.py) 剥除 Windows 成对引号防包装器绕过；[guard_ext.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/extensions/builtin/guard_ext.py) 对 `apply_patch` 补读前锁与 `turn_end` 清理 checkpoint；[chat_adapter.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/bridge/chat_adapter.py) 与 [persist.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/services/chat/persist.py) 精准绑定 `db_message_link`、Turn 独立 Token 落库、Worktree 快照刷新及 JSONL/MCP 对齐主工作区；[session_runner.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/bridge/session_runner.py) 清理校验对象身份；[test_web_tools_ext.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/extensions/builtin/test_web_tools_ext.py) 恢复索引分析路径并适配 Java Docker Maven 命令。
- [x] **后端服务、沙箱、Git、Patch 与 Skills（Wave 2C）**：[extras.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/services/chat/extras.py) 增量压缩；[prepare.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/services/chat/prepare.py) 编辑清空旧摘要与视窗复检；[persist.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/services/chat/persist.py) 删除会话前中止任务与清理 Worktree/JSONL/检查点；[ai_settings_service.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/services/ai_settings_service.py) 修复跨供应商密钥校验误报与删空套餐复活；[sandbox.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/sandbox/sandbox.py)/[test_runner.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/sandbox/test_runner.py) 子进程中文编解码回退与容器强清理；[git_service.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/services/git_service.py) 支持中文路径、保留首列状态、过滤 `.codehive/` 与完整展开重命名后缀；[kb_tools_ext.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/extensions/builtin/kb_tools_ext.py)/[kb/patch.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/kb/patch.py) 多 hunk/空上下文行/行尾保留；[store.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/session/store.py)/[skills/registry.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/skills/registry.py)/[skills/commands.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/skills/commands.py) 坏行容错、branch 游标持久化及 user 级 `.codehive` 优先权修复。
- [x] **前端交互与并发竞态（Wave 3）**：[useChatSession.ts](file:///d:/Develop/Code%20project/agent_develop/CodeHive/frontend/src/features/chat/useChatSession.ts) 引入 `sessionEpochRef` / `streamTokenRef` / `turnStartBubbleByUserMsgIdRef` 防串台/错序与运行中带图提示、`conversationBridge` 消费防误回跳；[AiPanel.tsx](file:///d:/Develop/Code%20project/agent_develop/CodeHive/frontend/src/features/chat/AiPanel.tsx) 附件透传、`/compact` 刷新上下文用量与光标处 `@` 补全；[MessageRow.tsx](file:///d:/Develop/Code%20project/agent_develop/CodeHive/frontend/src/features/chat/MessageRow.tsx) 接入 `collapseTiming === "manual"`；[ComposerSeat.tsx](file:///d:/Develop/Code%20project/agent_develop/CodeHive/frontend/src/features/chat/seats/ComposerSeat.tsx) 跨会话重置思考覆写及 `/image` 清空输入；设置面板防 `webFetch` refetch 覆盖、补传 `profile_id` 与切非思考模型清零思考级别。

### 批次 P2-S：架构收口与长尾细节修复（Wave 4）
- [x] **后端 P2 收口**：[runtime.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/ai/runtime.py) 统一鉴权配置判定；[subagent_ext.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/extensions/builtin/subagent_ext.py) 透传父 `abort_event` 与报错；[skills/registry.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/skills/registry.py) BOM 剥离与 YAML 多行列表；[kb_tools_ext.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/extensions/builtin/kb_tools_ext.py) `rg` 超时杀进程与 `glob` 绝对路径拦截；[api/chat.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/api/chat.py)/[ui_bridge.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/extensions/ui_bridge.py) 归属校验与导出格式约束；[checkpoint_service.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/services/checkpoint_service.py) 原子写盘与二进制保护；[core_tools.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/tools/core_tools.py) 大文件上限/`new_string` 校验/行尾保留；[citations.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/kb/citations.py) 优先磁盘实际行数；[fork.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/services/chat/fork.py) 克隆消息清零 Token 统计。
- [x] **前端 P2 收口**：[useChatSession.ts](file:///d:/Develop/Code%20project/agent_develop/CodeHive/frontend/src/features/chat/useChatSession.ts) 压缩 DataURL 前缀校验；[MessageRow.tsx](file:///d:/Develop/Code%20project/agent_develop/CodeHive/frontend/src/features/chat/MessageRow.tsx) `steps` 不可变更新与 `turnCheckpointId` 兜底提取；[TurnContext.tsx](file:///d:/Develop/Code%20project/agent_develop/CodeHive/frontend/src/features/chat/TurnContext.tsx) 过滤 `thinking`/`text`；[SecuritySection.tsx](file:///d:/Develop/Code%20project/agent_develop/CodeHive/frontend/src/features/settings/SecuritySection.tsx) 独立控制本地标记开关；[shortcuts.ts](file:///d:/Develop/Code%20project/agent_develop/CodeHive/frontend/src/lib/shortcuts.ts) 兼容字面 `+` 组合键；[CodeExplorerPage.tsx](file:///d:/Develop/Code%20project/agent_develop/CodeHive/frontend/src/features/explorer/CodeExplorerPage.tsx) 修正 `Ctrl+P` 提示与保存后刷新 git 状态；[api.ts](file:///d:/Develop/Code%20project/agent_develop/CodeHive/frontend/src/lib/api.ts) 导出补齐 401 重签与超时。

---

## 五、全栈复审二次收口归档（2026-12-02 · R1–R3 / H1–H8 / 剩余 P2 与遗漏子项）

> 严格对照 [全栈审计复审与收口清单.md](file:///d:/Develop/Code%20project/agent_develop/CodeHive/docs/reviews/%E5%85%A8%E6%A0%88%E5%AE%A1%E8%AE%A1%E5%A4%8D%E5%AE%A1%E4%B8%8E%E6%94%B6%E5%8F%A3%E6%B8%85%E5%8D%95.md)，对全部新引入回归（R1–R3）、高危遗留（H1–H8）、2 项未修 P2 与 16 处前后端遗漏子项彻底收口，并保持数据库零 DDL 变更与既有一切正确行为不受损。

- [x] **第一优先级回归清零（R1–R3）**：[ModelDirectorySection.tsx](file:///d:/Develop/Code%20project/agent_develop/CodeHive/frontend/src/features/settings/ModelDirectorySection.tsx) 修复 `Esc` 反提交与 `Enter`+`blur` 双提交；[AiSettingsPanel.tsx](file:///d:/Develop/Code%20project/agent_develop/CodeHive/frontend/src/features/settings/AiSettingsPanel.tsx) 引入 `customMode` 防输入命中预设卸载表单并修复首次自定义 `profile_name` 落盘；[model_directory.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/ai/model_directory.py) 阻断副套餐借用主套餐密钥；[patch.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/kb/patch.py) 与 [kb_tools_ext.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/extensions/builtin/kb_tools_ext.py) 修复多 hunk 空分隔行误判、纯 `+` hunk 误覆写整文件与 CRLF 保留。
- [x] **并发、安全与扩展防线加固（H1–H3）**：[session_runner.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/bridge/session_runner.py)（含门面 [session_runner.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/services/chat/session_runner.py)）与 [chat.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/api/chat.py) 引入 `reserve_conversation_run` 原子占位统一拦截 `chat/stream` 并发与 `approve-plan` 冲突；[execution.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/sandbox/execution.py)/[core_tools.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/tools/core_tools.py)/[approval.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/extensions/builtin/approval.py) 补齐 `CommandRiskLevel.DANGEROUS` 拦截（P2 #13）、`cmd` 单引号/PowerShell 引号绕过及无前缀带时间戳补丁提取；[__init__.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/extensions/builtin/__init__.py)/[guard_ext.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/extensions/builtin/guard_ext.py)/[loop.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/loop.py) 调整扩展优先级并绑定 `call.id` 严格回收放行标记。
- [x] **压缩、窗口、AI 协议与持久化容错收口（H4–H7）**：[compaction_ext.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/extensions/builtin/compaction_ext.py) 禁止仅 mask 路径覆写主消息、修通 `<=4` 轮缩轮、补 `is_reminder=True`、避开 `tool_result` 锚点并保留前序摘要；[model_directory.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/ai/model_directory.py) 与 [ai_settings_service.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/services/ai_settings_service.py) 根除 32K/8K 缓存毒化；[types.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/ai/types.py)/[pipeline.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/pipeline.py)/[stream.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/ai/stream.py)/[loop.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/loop.py) 支持 Anthropic 多 thinking 块回放、源头扣减 `cached_tokens` 与补全 abort/steering 分支；[store.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/session/store.py) 捕获损坏 `branch_cursor`。
- [x] **前端 P0 交互与剩余 P2 / 遗漏子项闭环（H8 + Batch 4）**：[useChatSession.ts](file:///d:/Develop/Code%20project/agent_develop/CodeHive/frontend/src/features/chat/useChatSession.ts)/[AiPanel.tsx](file:///d:/Develop/Code%20project/agent_develop/CodeHive/frontend/src/features/chat/AiPanel.tsx)/[AppShell.tsx](file:///d:/Develop/Code%20project/agent_develop/CodeHive/frontend/src/components/layout/AppShell.tsx) 封死会话绑定混拼与覆写、修通默认闭屏 `Ctrl+\`` 建终端与会话快捷键、锚定 `active_user_message_id` 插位并消除重连切 Turn 窗口；完成 P2 #10（`ApplyGate` 防 `\r\r\n`）、P2 #18（`SecuritySection` 全局允许禁用开关）、Worktree 4 处 `trust_root` 收口、OAuth `LLMProfile.configured` 支持、[protocols.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/ai/protocols.py)/[gateway.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/ai/gateway.py) 协议细节以及前后端全部契约/防抖/校验项。

---

## 六、2026-12-02 核验结论与新增遗漏项（Pi 基线 `cf8c2dc`）

> 核验方式：4 个只读子代理分别核验第二节 (A) #1–#8、(A) #9–#15 + (B) #16–#20、(B) #21–#25 与第三/四节打勾项抽查，并对 Pi 最新源码（`cf8c2dc`）逐条复核引用。CodeHive 基线为主工作区当前代码（含未提交改动）。本节行号以本次核验为准，上文旧行号可能已漂移。

### 6.1 属实性结论

- 第二节 25 项：**19 项属实（仍未实现）/ 6 项部分属实（#6、#7、#8、#11、#13、#20，描述已按 6.2 与正文更新）/ 0 项不属实**。
- 已完成批次抽查 35 项（P0 8、P0-R 4、P0-S 5、P1-S 4、P2-S 5、P1 3、P2 2）：全部找到对应实现，未发现严重半修复或回归；2 处轻微文档偏差已在本修订中更正（见第三节 P0 第 6 条与第四节 P1-S 首条）。

### 6.2 Pi 引用精确化（按 `cf8c2dc`）

1. **#1**：失败尝试处理已从“移除消息”升级为 append-only `context_edit` 剔除（`session-manager.ts` 的 `ContextEditEntry`），并新增 `isRecoverableLength()` 的 length-stop 恢复。
2. **#2**：增量流式 JSON 解析已拆到 `packages/ai/src/utils/streaming-json.ts`；`json-parse.ts` 负责修复与最终解析。
3. **#3**：“流内断流重试”实为 **turn 级重跑**（剔除失败响应后 `agent.continue()`）；provider 层只重试响应头之前的失败，不续接同一 SSE 字节流。
4. **#10**：`shouldStopAfterTurn` 已不存在，改由 `finishTurn`（返回 end/continue）承接，并新增 `prepareRequest` 每请求钩子。
5. **#24**：Deferred Tools 已演进为 `tool_search`（BM25 检索）+ `SystemMessage.toolsAdded/toolsRemoved` 增量声明。
6. 其余：**#8** 模板还支持 `${@:-default}`、`${ARGUMENTS:-default}` 与 `:start:length` 切片；**#25** Pi 的 UI 槽位是命令式 `setStatus/setWidget/setFooter`，非声明式。

### 6.3 新增遗漏项（原 25 项之外，比对 `cf8c2dc`）

| # | 能力 | 价值 | 成本 | 说明 |
|---|---|---|---|---|
| 26 | **Prompt Cache 生命周期管理（TTL 预热 + 缓存浪费归因）** | 高 | M | Pi `cache-warming.ts` 按 TTL 90% 调度 `maxTokens:1` 重放预热，以“预期节省 ≥ $0.05”为门槛；`cache-stats.ts` 计算空闲导致的缓存失配浪费。CodeHive 仅有 `cache_control` 断点，无预热与归因 |
| 27 | **Codemode 脚本化工具编排 + 嵌套工具调用** | 高 | L | 模型在沙箱内写脚本批量调用工具（`tools.*`、`Promise.allSettled`），嵌套调用复用完整工具管线（含校验/钩子/用量归因）；减少模型往返与大输出入上下文 |
| 28 | **虚拟模型与按请求动态路由** | 高-中 | M-L | 每次请求按原因（用户消息/工具续跑/重试）选择物理模型，支持自动降级/升级；CodeHive 模型在 `prompt()` 入口锁定，仅有静态角色路由 |
| 29 | **append-only 上下文剔除 + 可恢复 length 截断续跑** | 中高 | M | 与 #1 配套：失败尝试用 `context_edit` 从模型投影中省略（原文保留），`isRecoverableLength` 触发一次有界恢复；替代当前流错误直接终止与 DB 删除式编辑 |
| 30 | **工具自描述与动态工具集增量声明** | 中 | M | 工具自带 `promptSnippet/promptGuidelines`，系统提示按 `allowed_tools` 组装；工具集变化以 `toolsAdded/toolsRemoved` 声明，避免提示宣传被过滤掉的工具 |
| 31 | **多类型模型运行时（分类器 / 图像生成）** | 中低 | M | 模型目录支持 chat/classifier/image 多类型与对应协议；可用于生成架构图/UI 草图或廉价意图判定 |
| 32 | **配置值间接引用与设置 Schema 校验** | 中低 | S-M | 支持 `$VAR`/`${VAR}`/`!command` 解析与设置 JSON Schema + 诊断，便于接 secret manager |
| 33 | **崩溃日志与一键问题报告包** | 低 | S-M | 记录最近崩溃、脱敏收集环境与会话尾部、打包报告 |

不建议照搬：TUI 专属能力、本地文件式会话/凭证存储、`/share` 外部分享、Pi 粗粒度并行/串行工具调度、Pi 本地 bash 执行模型、细粒度扩展钩子、内嵌 llama.cpp/evals、`durable`/`chord` 运行时。

### 6.4 修订后的建议顺序（2026-12-02）

- **批次 S1（上下文稳定性）**：#7 token 预算切分 → #1 overflow 恢复（并入 #29 append-only 剔除与 length 恢复）→ #2 + #9 工具参数治理 → #3 可中断重试。
- **批次 S2（成本与体验）**：#26 缓存预热与归因 → #4 工具实时流式 → #5 读图 → #8 skills 索引 → #13 grep 早停 → #15 `AGENTS.md`/`CLAUDE.md` 兼容。
- **按需**：#27 Codemode、#28 动态路由、#30–#33。

### 6.5 二轮终审缺陷收口同步（2026-12-02）

- [全栈审计复审与收口清单.md](file:///d:/Develop/Code%20project/agent_develop/CodeHive/docs/reviews/全栈审计复审与收口清单.md) 第零章识别的 **F1–F9** 与 **L1–L7** 共 16 项已全部修复并通过带库全量校验（后端 `ruff` 0 错、`alembic check` 零 DDL 变更、`pytest` 0 失败；前端 `typecheck` 0 错、`vitest` 38 文件 188 用例全过、`vite build` 35.58s 成功），与本演进清单相关的关键基础约束同步固化：
  - **上下文与缓存稳定**：Anthropic `thinking` 块合并顺序保护与 `cache_control` 非 thinking 块落点、压缩冷却期持续执行工具观察折叠、单交接单不重复套娃；
  - **会话树与并发运行时**：`JsonlSessionStore.branch(None)` 根节点游标精确回放、多轮 `turn_start(user_message_ids)` 跟踪、并发只读工具批次通过 `ContextVar` 与 `set[str]` 隔离授权上下文；
  - **Worktree 与安全隔离**：Worktree 记忆与子代理信任根统一对齐主仓 `trust_root`、`apply_patch` Star Patch 与壳包装器/Windows 引号注入加固、副套餐密钥严格隔离。

### 6.6 Wave 3（#24 / #19）与三项非阻断小收口落地（2026-12-07）

- **#24 约束采样与 Deferred Tools（已实现）**：
  - [structured_output.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/ai/structured_output.py)：实现 `OutputConstraint`（`json_object` / `json_schema` / `grammar`）、递归 Strict JSON Schema 归一化（补全 `additionalProperties: false`、`required` 与可选字段 `null` 联合类型）、三协议载荷翻译与 `validate_constrained_output`；[gateway.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/ai/gateway.py) 与 [stream.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/ai/stream.py) 已全面接入，`ToolDefinition.strict=True` 自动输出严格 Schema。
  - [deferred.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/tools/deferred.py) 与 [base.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/tools/base.py)：实现工具 `deferred` 标记、`ToolRegistry.activate_tools/auto_defer_if_needed` 与零外部依赖 BM25 `tool_search` 元工具（支持关键词与 `select:` 精确直选）；[mcp_skills_ext.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/extensions/builtin/mcp_skills_ext.py) 超阈值自动延迟加载 MCP 工具；[loop.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/loop.py) 轮内检测工具集合变化并原位刷新 Schema/系统提示及产出 `ToolsAddedEvent`/`ToolsRemovedEvent`。
- **#19 用户自定义动态扩展加载与热重载（已实现）**：
  - [loader.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/extensions/loader.py)：扫描用户级 `~/.codehive/extensions` 与项目级 `<trust_root>/.codehive/extensions`（严格受 `is_repo_exec_config_trusted` 信任门控制，未信任记录为 `blocked_untrusted` 绝不导入执行）；支持符号链接逃逸拦截、512 KiB 文件限制与错误隔离。
  - [api.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/extensions/api.py) 与 [runner.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/extensions/runner.py)：补充 `ctx.append_custom_entry(...)`（JSONL 持久化）、`api.register_command(...)`、核心内置工具防篡改校验及 `unload_dynamic` / `reload_dynamic` 热卸载重载。
  - [extensions.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/api/extensions.py)、[prepare.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/services/chat/prepare.py) 与 [AiPanel.tsx](file:///d:/Develop/Code%20project/agent_develop/CodeHive/frontend/src/features/chat/AiPanel.tsx)：接入 `/reload` 聊天命令、动态斜杠命令执行及 `GET/POST /api/workspaces/{id}/extensions(/reload)` 端点。
- **三项小收口（已完成）**：
  - **#28 `upgrade_on_success` 运行时恢复**：[runtime.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/ai/runtime.py) `record_route_outcome` 与 [gateway.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/ai/gateway.py) / [stream.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/ai/stream.py) 在开启 `upgrade_on_success` 且降级重试完整成功后立即清零降级态并标记 `upgraded_on_success`；
  - **#30 工具提示边界保护**：[prompts.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/skills/prompts.py) 增加 `<!-- codehive:tool-prompt:start/end -->` 唯一边界标记并保持 `## 可用工具` 首行兼容，无标记文本从末尾严格匹配列表结构，防止误删正文内容；
  - **#33 崩溃缓冲分桶**：[logging.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/core/logging.py) 将服务端与客户端 `client-error` 分桶隔离存储，[diagnostics.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/api/diagnostics.py) 输出 `server_crash_count` / `client_crash_count`。
- **实测验证**：后端 `ruff check` 0 错、`alembic check` 零 DDL 变更、58 项定向新测与全量 `pytest` 0 失败（仅 7 个 Windows 平台权限/符号链接受限跳过）；前端 `typecheck` 0 错、`vitest` **47 文件 291 用例全部通过**、`vite build` 打包成功（27.49s）。

### 6.7 Wave 4（#21 / #27 / #23 / #25）生态与平台化能力落地（2026-12-07）

- **#21 更多原生协议（Gemini / Vertex AI / AWS Bedrock / Azure OpenAI · 已实现）**：
  - [native_protocols.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/ai/native_protocols.py)、[protocols.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/ai/protocols.py) 与 [stream.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/ai/stream.py)：零新增第三方 SDK 依赖，基于纯标准库与 `httpx` 实现 Google Gemini（AI Studio `generateContent`/`streamGenerateContent?alt=sse`、`x-goog-api-key` 头鉴权防 URL 泄漏与 Schema 清洗）、Google Vertex AI（Bearer ADC 鉴权）、AWS Bedrock Converse/ConverseStream（纯标准库 AWS SigV4 签名与 CRC32 二进制 EventStream 帧编解码）及 Azure OpenAI（`deployments/{model}/chat/completions` 与 `api-version` 查询参数 / `api-key` 头）；
  - [structured_output.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/ai/structured_output.py)、[catalog.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/ai/catalog.py)、[credentials.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/ai/credentials.py)、[model_directory.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/ai/model_directory.py) 与 [AiSettingsPanel.tsx](file:///d:/Develop/Code%20project/agent_develop/CodeHive/frontend/src/features/settings/AiSettingsPanel.tsx)：补齐新协议结构化输出约束、预设目录、多模态 501 守卫与前端协议选择器。
- **#27 Codemode 脚本化工具编排（已实现）**：
  - [codemode.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/tools/codemode.py)、[codemode_ext.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/extensions/builtin/codemode_ext.py) 与 [loop.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/loop.py)：注册 `run_codemode` 工具，内置 AST 静态安全沙箱（仅放行 9 个白名单纯标准库，禁用双下划线属性与 `eval/exec/open`）、`tools.call` / `tools.<name>` / `tools.batch` 异步并发编排、调用步数/超时/递归阻断与输出密钥脱敏；嵌套工具调用通过 `_execute_single_tool` 完整复用权限守卫、Schema 校验与 `allowed_tools` 范围约束。
- **#23 无头模式 / JSON-RPC / 嵌入式 SDK（已实现）**：
  - [sdk.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/sdk.py) 与 [cli.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/cli.py)：提供脱离 Web/DB 依赖的嵌入式 `CodeHiveSDK`（支持自定义 `ModelProvider`、`stream_prompt`、`run_prompt`、`reload_extensions`）、`python -m app.cli -p --output text|json` 无头 Print 模式（NDJSON 事件流），以及 `--mode jsonrpc` JSON-RPC 2.0 进程服务端（`JsonRpcServer`，支持 `initialize`、`prompt` + `codehive/event` 流式通知、`abort`、`tools/list`、`extensions/reload`、`session/reset`、`shutdown` 及标准错误码）。
- **#25 包管理器与 UI 声明式槽位（已实现）**：
  - [packages.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/extensions/packages.py)、[packages.py (API)](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/api/packages.py)、[loader.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/extensions/loader.py)、[registry.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/skills/registry.py) 与 [prepare.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/services/chat/prepare.py)：支持 `local` 目录/归档、`git` 仓库与 `npm` registry tarball 安装/列表/卸载到用户级或受信任项目级 `.codehive/packages/`，严防 Tar/Zip Slip、符号链接逃逸与 Git 参数注入，联动自动加载包内扩展与技能并接入 `GET/POST/DELETE /api/workspaces/{id}/packages` 与 `/pkg` 命令。
  - [api.py](file:///d:/Develop/Code%20project/agent_develop/CodeHive/backend/app/agent/extensions/api.py)、[useChatSession.ts](file:///d:/Develop/Code%20project/agent_develop/CodeHive/frontend/src/features/chat/useChatSession.ts)、[ExtensionSlots.tsx](file:///d:/Develop/Code%20project/agent_develop/CodeHive/frontend/src/features/chat/ExtensionSlots.tsx) 与 [AiPanel.tsx](file:///d:/Develop/Code%20project/agent_develop/CodeHive/frontend/src/features/chat/AiPanel.tsx)：打通 `ctx.set_ui_slot` / `clear_ui_slot` → `ui_slot` SSE 事件 → 前端 `status` / `widget` / `footer` 声明式渲染槽位。
- **实测验证**：后端 `ruff check` 0 错、`alembic check` 零 DDL 变更、Wave 4 四组定向测试（26/26）与全量 `pytest` 退出码 0（0 失败，仅 7 个 Windows 平台权限/符号链接受限跳过）；前端 `typecheck` 0 错、`vitest` **48 文件 294 用例全部通过**、`vite build` 打包成功（30.46s）。
