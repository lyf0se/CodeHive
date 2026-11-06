# 28 · Harness v2 切片合订（三）· H3–H4

> 状态：**合订归档** · 2026-11-06 · 只做合并，不改正文
> 覆盖：本文档由原 `docs/43`–`docs/50` 共 8 份逐刀切片文档合并而成。
> **本文档由原 docs/43–docs/50 合并**（原文件已归档删除，正文与验证证据逐字保留在本文件各小节内）。
> 原编号定位：原文中的 `docs/NN` 交叉引用（如「见 docs/30 §8」）**保持原样、未按新编号改写**；请先用下方映射表把原编号定位到本文档的对应小节，再在该小节内按原 `§N` 找段落。
> 合集主题：chat 回归测试的 ledger 数据卫生、H5 投影 fold 与只读端点、H6 AssemblySnapshot / CapabilityRegistry、run 四表迁移、H1/H2 重放与 /chat 端到端补证、RunStore、SSE ingest 写侧、search_code 工具桥

## 合订说明与原文映射

- 「本文件小节」列按本文 `## 原 docs/…` 小节的出现顺序编号（§1 = 首个小节），与原文编号升序一一对应。
- 原文正文中以 `# ` 开头的行均位于代码围栏内，属 shell / Python 注释，不是文档标题。
- 原文指向旧文件名的相对链接（如 `26-harness-v2-h0-contract-freeze.md`）随原文件删除而失效；请用下表定位，不要按链接跳转。
- 原文的「状态」「明确未完成 / 已知限制」等自我限定表述一律保留，不因合订而上调。

| 原编号 | 本文件小节 | 原标题 |
|---|---|---|
| `docs/43` | §1 | 测试数据卫生：chat 回归测试的 ledger 孤儿行清理 |
| `docs/44` | §2 | Harness v2 H5 第一刀：Trajectory / SessionList 投影 fold 与只读查询端点 |
| `docs/45` | §3 | Harness v2 H6 第一刀：AssemblySnapshot / CapabilityRegistry / effect 撤销 |
| `docs/46` | §4 | Harness v2 §9.1 收尾：run_specs / run_nodes / workspace_changes / assembly_runs 四表 + 迁移（阶段记录） |
| `docs/47` | §5 | Harness v2 H1/H2 退出条件补证：重放一致性 + 真实 /chat 端到端（stub LLM） |
| `docs/48` | §6 | Harness v2 H4 第四刀：RunStore —— engine 结算落库 + 持久恢复（持久半边） |
| `docs/49` | §7 | Harness v2 — SSE ingest 写侧收口与旧 messages 单 writer 证明（H2 切片） |
| `docs/50` | §8 | Harness v2 · H3 第二刀：search_code 接入 ToolPipeline（chat_tool_bridge） |

---

## 原 docs/43 · 测试数据卫生：chat 回归测试的 ledger 孤儿行清理

> 状态：DONE。修复 `tests/test_chat_contract.py` 对开发库遗留的 ledger 孤儿行（hooks 接线用例真实提交事件/投影、但用例结束只清理 workspace/gateway stub）；实测一次运行新增孤儿（修复前再跑两次命令 1 的增量依次为 10 事件 / 5 投影 / 5 stream），修复后增量为 0。`tests/test_chat_stream.py` 经实测**不产生**任何 ledger 行（见 §2.2），保持原样未改。既有历史孤儿行按 lead 指示**默认不清理**，留待后续裁决。· 2026-11-05
> 上游：[40 · Chat 接入 ledger 事件与投影](40-harness-v2-chat-ledger-hook.md)（ledger 钩子与 `record_turn_safely`）；参照清理范式：`backend/tests/test_harness_v2_chat_ledger_hook.py` 的 `conversation_id` fixture。

## 1. 缺陷事实与根源

- 现象：跑一次 `uv run pytest -q tests/test_chat_contract.py tests/test_chat_stream.py -rs` 后，开发库 `ledger_events` / `projection_snapshots` 留下「`stream_id` 是 UUID、无对应 `conversation` 行」的孤儿行，每跑一次继续累积。
- 数字（本地 Postgres，只读统计口径：`stream_id ~ UUID 正则` 且 `NOT EXISTS (SELECT 1 FROM conversations WHERE id::text = stream_id)`）：
  - 修复前基线 1：`ledger_events` 28/28 孤儿、`projection_snapshots` 14/14 孤儿（约 28 行 / 14 行 / 14 个 stream，与 lead 实测一致）。
  - 修复前基线 2（再跑一次命令 1 后）：38/38、19/19——**单次运行新增 10 行事件 + 5 行投影 = 5 个 stream**，每个 stream 2 条事件 + 1 条投影。
- 根源：`app/services/chat/ledger_hook.py` 的 `record_turn_safely`（docs/40 修复后）默认 `commit=True`，把一轮问答真实提交到库；但 `test_chat_contract.py` 的用例只清理 gateway stub 与 workspace，没有按 `stream_id`（= conversation id）清理 `ledger_events` / `projection_snapshots`。孤儿产生于 workspace 被清理（conversation 随之消失）而 ledger 行无 FK 无从级联删除。
- 产生 ledger 行的用例（`test_chat_contract.py` 全部 5 个走 DB 的用例）：
  1. `test_stream_event_sequence_without_tools`（流式 LLM 分支 → 落库 + 钩子）
  2. `test_stream_with_tool_loop_yields_tool_steps`（tool loop → 落库 + 钩子）
  3. `test_stream_fallback_when_llm_not_configured`（messages 为空仍走落库路径 → 钩子）
  4. `test_answer_question_with_llm`（非流式 → `answer.py` 钩子）
  5. `test_answer_question_fallback_without_llm`（LLM 未配置 fallback → 仍落库 + 钩子）
- `test_chat_stream.py` 的 3 个用例（`format_sse` 纯函数、`LLMGateway.stream` × 2 均用 fake HTTP client）**不触数据库**，实测不产生 ledger 行；无需清理。

## 2. 修复方式

只改 `backend/tests/test_chat_contract.py`；`backend/tests/test_chat_stream.py` 与任何 `app/*` 文件均未改动。

### 2.1 `test_chat_contract.py`

1. 新增辅助函数 `_delete_ledger_rows(db_session, conversation_id)`：与 `test_harness_v2_chat_ledger_hook.py` 的清理同款——按 `stream_id == <本会话 id>`（含同前缀 `event_id`）删除 `ledger_events` 与 `projection_snapshots` 中属于本用例的行，删除后 `await db_session.commit()`。**不做全表删除**，不触碰其它测试数据。
2. 清理接入点照该文件既有清理风格：
   - 3 个流式用例：在既有 `finally:`（恢复 `chat_stream.LLMGateway`）中追加 `await _delete_ledger_rows(db_session, conv_id)`。
   - 2 个非流式用例：`finally` 中恢复 stub；返回 `conversation_id`（`result.conversation_id`，即 ledger `stream_id`）后，在断言前调用 `if conv_id is not None: await _delete_ledger_rows(...)`。
3. 不吞测试失败：清理在 finally 中被 await，若清理自身失败，测试照常显失败（与参照 fixture 同语义）；若测试体先失败，finally 里 stub 恢复与流式清理仍执行。清理只删除本用例用例产生的 stream 行，不影响被测钩子行为与断言（§4 验证 0 failed）。
4. `test_prepare_chat_with_active_index` 不触发 ledger 钩子（只建 conversation/用户消息），不加清理。

### 2.2 `test_chat_stream.py`

- 阅读确认 3 个用例全部不触 DB（无 `db_session` / `SessionLocal` / conversation 依赖；HTTP 均为 fake client）。修复前基线 2 的 5 个新增 stream 可由 `test_chat_contract.py` 的 5 个用例完全对应，`test_chat_stream.py` 无增量。据此**该文件保持原样**，不追加空转清理代码。

## 3. 边界（明确不做）

- 不改 `app/services/chat/*`、`app/harness/*`、`app/models/*`、`alembic/*`、`conftest.py`、`pyproject.toml`、其它任何测试文件、前端、`docs/25`–`docs/42`、`README.md`、`docs/00-index.md`、`docs/06-multi-agent.md`。
- 不清理 dev 库既有历史孤儿行（28 行 / 19 行基数里的既有部分原样保留）；只保证「以后不新增」。

## 4. 验证

环境：真实本地 Postgres；`uv run` 前置 `$env:UV_CACHE_DIR = Join-Path $env:TEMP 'codehive-r10-hygiene-uv-cache'`。统计口径见 §1（只读 SELECT，脚本位于仓库外 `%TEMP%`）。

| # | 命令 | 关键输出 | exit |
|---|---|---|---|
| 1 | `uv run pytest -q tests/test_chat_contract.py tests/test_chat_stream.py -rs` | `..........` `[100%]`（10 passed，0 failed 0 skipped） | 0 |
| 2 | `uv run pytest -q tests/test_harness_v2_chat_ledger_hook.py tests/test_harness_v2_chat_ledger.py -rs` | `...............` `[100%]`（15 passed） | 0 |
| 3 | `uv run ruff check tests/test_chat_contract.py tests/test_chat_stream.py` | `All checks passed!` | 0 |
| 4 | 只读孤儿核对（统计脚本，两次） | 本次命令 1 之后新增孤儿 **0** 行（38/38、19/19 与运行前完全一致） | 0 |

命令 4 的对照明细（修复闭环）：

| 时刻 | `ledger_events`（孤儿/总数） | `projection_snapshots`（孤儿/总数） |
|---|---|---|
| 修复前基线 1 | 28 / 28 | 14 / 14 |
| 修复前基线 1 + 跑一次命令 1 | 38 / 38 | 19 / 19 |
| 修复后跑一次命令 1 | 38 / 38（**增量 0**） | 19 / 19（**增量 0**） |
| 修复后命令 2 跑完再核 | 38 / 38 | 19 / 19 |

## 5. 自审清单

- 只删本用例产生的行：按 `stream_id == <该用例会话 id>` 精确删除（含同前缀 `event_id`），无全表删除与跨用例删除。✅
- 不吞测试失败：清理在既有 finally / 断言前显式 await，失败即测试失败；未用 try/except 包裹清理。✅
- 未越界：仅改 `tests/test_chat_contract.py` + 新建本文件；`test_chat_stream.py` 实测无需改动并逐项说明；历史孤儿行未动。✅

---

## 原 docs/44 · Harness v2 H5 第一刀：Trajectory / SessionList 投影 fold 与只读查询端点

> 状态：本切片完成（`trajectory` / `session-list` 两个纯函数 fold + 注册辅助 + 3 个只读查询端点 + 14 个用例），**不声称 H5 Phase 完成** · 2026-11-06
> 上游：[25 · Harness v2 总体设计](25-codehive-harness-v2.md) §6.2（投影表 `TrajectoryProjection` / `SessionListProjection` 行，544–557）、§6.3（Host/Client 边界）、§9.2（投影一致性）、§11.2（API 行 781）、§12 H5（835–839）；[33 · Ledger repository](33-harness-v2-ledger-repository.md)；[36 · follow/page 与 SSE 兼容](36-harness-v2-follow-page-and-sse-compat.md)

## 1. 定位与边界

docs/25 §6.2 投影表要求：`TrajectoryProjection`（run/node/tool/approval 事件 → Run Board / Trace）与 `SessionListProjection`（run/session lifecycle → 列表）。本刀落**后端数据源与查询端点**：

1. `app/harness/projections.py`：`trajectory_fold` / `session_list_fold` 两个纯函数 + `register_default_projections`；
2. `app/api/harness_events.py` 追加 2 个只读端点（不动既有 `page` / `follow`）；
3. `tests/test_harness_v2_projections.py`（14 用例：10 纯函数 + 4 真实 PG/HTTP）；
4. 本文档。

边界（严格不做）：

- 只读：新端点不写 ledger、不写投影行（现场计算结果**不落库**，见 §3.1）；
- **未做全局 `GET /api/harness/streams` 列表端点**（见 §3.3 降级说明）；
- 未接前端（SessionClient / Run Board / Sidebar 组件消费 projection 是前端切片）；
- 未做 WebSocket、未做授权（沿用现有全局 token 约定）；
- 不改 `harness/ledger.py`、`ledger_store.py`、`run_engine.py` 等任何既有模块；`harness_events.py` 只追加路由与常量，`page` / `follow` 行为与测试原样通过；
- **不声称 H5 Phase 完成**：docs/25 §12 H5 的退出条件（组件 props-only、断线/审批刷新/证据恢复 e2e、Vitest/Playwright）均未达成。

## 2. 交付物（4 个文件）

| 类型 | 路径 | 内容 |
|---|---|---|
| 新建 | `backend/app/harness/projections.py` | `TRAJECTORY_TARGET` / `SESSION_LIST_TARGET`、`trajectory_fold`、`session_list_fold`、`register_default_projections` |
| 追加 | `backend/app/api/harness_events.py` | `ALLOWED_PROJECTION_TARGETS`、`default_projection_registry()`、`read_projection`、`read_trajectory` |
| 新建 | `backend/tests/test_harness_v2_projections.py` | 14 个用例 |
| 新建 | `docs/44-harness-v2-h5-projections-and-endpoints.md` | 本文件 |

## 3. API 与实现要点

### 3.1 `projections.py`：确定性 fold

确定性口径（与 `chat_snapshot_fold` 的「任意事件顺序重放结果一致」同要求，docs/25 §6.2「删除任一 projection 行后重放必须得到相同状态」）：

- **计数类**（`attempts` / `message_count`）只做加法，顺序无关；
- **取最大类**（`started_at_seq` / `last_seq` / `last_activity_*`）用 `max` 或「更大 seq 才覆盖」；
- **状态类**（node/run 的 `status` / `error` / `finished_seq` / `settlement`）用 **seq 锚定**：只有当前事件 seq 不小于已记录锚点（节点 `finished_seq`、run 层 `settlement._seq`）时才应用状态迁移。按 seq 升序重放时条件恒成立（行为与直觉一致），乱序时旧事件被挡在锚点外。

`trajectory_fold` 产出结构：

| 字段 | 类型 | 说明 |
|---|---|---|
| `run_id` | `str \| None` | 最近一次 `run/started` 的 `run_id`（回落 `stream_id`） |
| `status` | `running/completed/failed/cancelled/superseded/needs_human/None` | `run/started` → running（无 settlement 锚点时）；`run/settled` → `payload["status"]`（终态白名单内，附 `_seq` 锚点，同 run 多次 settle 只认更大 seq） |
| `nodes[node_id]` | `{"status","attempts","started_at_seq","finished_seq","error"}` | `node/started` 计 attempts + started_at_seq(max)；`node/completed|failed|cancelled|blocked|superseded`、`escalation/raised` 更新终态锚点；`escalation/resolved` 回 pending；`approval/asked(human_gate=true)` → needs_human（gate 零执行，无 node/started）；`node/retry` 不改状态；其余 `approval/*` / `tool/*` 只保证条目存在 |
| `settlement` | `dict \| None` | 最近一次 `run/settled` payload + `_seq` 锚点 |
| `last_seq` | `int` | 已见最大事件 seq |

`session_list_fold` 产出结构：

| 字段 | 类型 | 说明 |
|---|---|---|
| `sessions[stream_id].last_seq` | `int` | 该 stream 最大已见 seq |
| `…last_activity_type` / `…last_activity_at` | `str \| None` | 最大 seq 事件的 type / `created_at` ISO（更大 seq 才覆盖） |
| `…message_count` | `int` | `user/message` / `assistant/message` / `message` 计数 |
| `…run_status` | `str \| None` | 仅 run 流：`run/started` → running；`run/settled` → 终态白名单值 |
| `last_seq` | `int` | 本投影已见最大事件 seq（跨 stream） |

未知事件类型**忽略**（不猜，docs/25 §6.1）；session 流消息对 `trajectory_fold`、run 流事件对 `session_list_fold` 的会话语义同样只做 last_seq 记账。

`register_default_projections(registry)`：补注册 `chat`（`chat_snapshot_fold`）/ `trajectory` / `session-list`，**已注册名不覆盖**（先查 `_folds` 再 register），重复调用幂等。

### 3.2 查询端点（`harness_events.py` 追加）

- `GET /api/harness/streams/{stream_id}/projection/{target}`：返回 `{"stream_id","target","last_seq","schema_version","state"}`。
  - `target` 白名单 `chat` / `trajectory` / `session-list`，其余 **404**（白名单外不重放、不猜测）；
  - 投影行存在 → 直接返回 `get_projection` 的 `last_seq` / `schema_version` / `snapshot`（映射为 `state`）；
  - 行缺失（含 stream 不存在 / 无事件）→ `window` + `registry.replay` **现场计算返回，不落库**——写投影是生产者（如 `ChatLedgerService`）的职责，只读端点不产生写副作用，也避免并发请求互相覆盖 last_seq；
  - stream 不存在 → **200 + 空 state**（`last_seq=0`），对齐 follow/page 刀「未知流返回合法空帧」的约定，不是 500/404；
  - 500 仅可能来自数据库本身故障，路由不做额外转换；`target`/路径参数由 FastAPI 声明式校验兜底（422 语义同 page 刀）。
- `GET /api/harness/streams/{stream_id}/trajectory`：`projection/trajectory` 的便捷别名，直接调 `read_projection(stream_id, "trajectory", db=db)`，两路由共享实现。
- 复用 sse_compat 刀的 `get_db` dependency 与 `LedgerStore`；进程级 `default_projection_registry()` 惰性初始化（fold 是纯函数，共享无并发风险）。

### 3.3 全局 streams 列表的降级说明（留待后续）

任务原案中的 `GET /api/harness/streams?...`（对 `session-list` 做全库聚合）**本刀不做**：`session-list` 是按事件流重放的投影，没有「跨 stream 一次性聚合」的索引支撑（`projection_snapshots` 按 `(stream_id, target)` 主键，`ledger_events` 按 `(stream_id, seq)`）；全库扫描在事件量增长后不可接受，且授权面（谁能看哪些 workspace 的会话列表）未定义。本刀降级为 per-stream 的 `GET /api/harness/streams/{stream_id}/projection/session-list`。全局列表需要：`sessions`/`runs` 汇总表 + 索引（例如由 run lifecycle 事件驱动写入）、workspace 级授权过滤、分页参数——留待 H5 后续切片与 docs/25 §12 的 Sidebar/History 页面一起设计。

## 4. 验证记录（原样输出，2026-11-06，`uv run` 于 `backend/`，`UV_CACHE_DIR=%TEMP%\codehive-r11-h5-uv-cache`）

命令 1：`uv run pytest -q tests/test_harness_v2_projections.py -rs`

```text
..............                                                          [100%]
```
说明：开发过程中 4 次失败迭代（乱序锚点、amend 构图、needs_human 下游零事件、message_count 默认值）均已修复；最终 `-rs` 运行 **无 skip**（本地 Postgres 可用，`database_ready` 未触发 skip），exit code 0。

命令 2：`uv run pytest -q tests/test_harness_v2_projections.py tests/test_harness_v2_sse_compat.py tests/test_harness_v2_chat_ledger.py tests/test_harness_v2_run_engine.py`

```text
..........................................................                [100%]
```
（57 passed——8 chat_ledger + 14 projections + 13 run_engine + 22 sse_compat，exit code 0；既有 follow/page 测试未受新端点影响。）

命令 3：`uv run ruff check app/harness/projections.py app/api/harness_events.py tests/test_harness_v2_projections.py`

```text
All checks passed!
```
（exit code 0。）

命令 4：`git status --short`

```text
 M README.md
 M backend/app/kb/retrieval.py
 M backend/app/main.py
 M backend/app/models/__init__.py
 M backend/app/services/chat/answer.py
 M backend/app/services/chat/prepare.py
 M backend/app/services/chat/stream.py
 M backend/app/services/chat/types.py
 M backend/tests/test_chat_contract.py
 M docs/00-index.md
 M docs/06-multi-agent.md
?? backend/alembic/versions/a7d3f9c1e5b8_add_knowledge_and_command_tables.py
?? backend/alembic/versions/c4e8b2f6a1d9_add_approval_requests.py
?? backend/alembic/versions/e5b0c9d2a7f1_add_run_and_assembly_tables.py
?? backend/alembic/versions/f1c8e3a5d7b2_add_ledger_persistence.py
?? backend/app/api/harness_events.py
?? backend/app/harness/
?? backend/app/models/approval.py
?? backend/app/models/knowledge.py
?? backend/app/models/ledger.py
?? backend/app/models/runs.py
?? backend/app/services/chat/ledger_hook.py
?? backend/tests/fixtures/
?? backend/tests/test_harness_v2_approval_store.py
?? backend/tests/test_harness_v2_assembly.py
?? backend/tests/test_harness_v2_chat_ledger.py
?? backend/tests/test_harness_v2_chat_ledger_hook.py
?? backend/tests/test_harness_v2_contracts.py
?? backend/tests/test_harness_v2_evidence_adapter.py
?? backend/tests/test_harness_v2_knowledge.py
?? backend/tests/test_harness_v2_knowledge_invariants.py
?? backend/tests/test_harness_v2_knowledge_tables.py
?? backend/tests/test_harness_v2_ledger.py
?? backend/tests/test_harness_v2_ledger_repository.py
?? backend/tests/test_harness_v2_ledger_store.py
?? backend/tests/test_harness_v2_presets.py
?? backend/tests/test_harness_v2_projections.py
?? backend/tests/test_harness_v2_replay_e2e.py
?? backend/tests/test_harness_v2_run_engine.py
?? backend/tests/test_harness_v2_run_governance.py
?? backend/tests/test_harness_v2_run_store.py
?? backend/tests/test_harness_v2_run_tables.py
?? backend/tests/test_harness_v2_sandbox.py
?? backend/tests/test_harness_v2_sse_compat.py
?? backend/tests/test_harness_v2_tool_pipeline.py
?? docs/25-codehive-harness-v2.md
?? docs/26-harness-v2-h0-contract-freeze.md
?? docs/27-harness-v2-d07-adr-proposal.md
?? docs/28-harness-v2-h1-h2-slices.md
?? docs/29-harness-v2-h2-persistence-slice.md
?? docs/30-harness-v2-h1-invariants-slice.md
?? docs/31-harness-v2-h1-evidence-adapter-slice.md
?? docs/32-harness-v2-knowledge-and-command-tables.md
?? docs/33-harness-v2-ledger-repository.md
?? docs/34-harness-v2-command-inbox-and-chat-ledger.md
?? docs/35-harness-v2-h3-tool-pipeline-slice.md
?? docs/36-harness-v2-follow-page-and-sse-compat.md
?? docs/37-harness-v2-persistent-approval.md
?? docs/38-harness-v2-graph-compiler-and-run-engine.md
?? docs/39-harness-v2-sandbox-and-apply-gate.md
?? docs/40-harness-v2-chat-ledger-hook.md
?? docs/41-harness-v2-h4-governance.md
?? docs/42-harness-v2-preset-mapping.md
?? docs/43-test-hygiene-chat-ledger-cleanup.md
?? docs/45-harness-v2-assembly-governance.md
?? docs/46-harness-v2-run-and-assembly-tables.md
?? docs/48-harness-v2-run-store.md
```
（exit code 0。以上为**原样输出**：此前各切片的文件均未提交，工作区本就处于该状态；本刀**未执行任何 git 写操作**，本刀自身只新增 `backend/app/harness/projections.py`（落在未跟踪的 `backend/app/harness/` 内）、修改未跟踪的 `backend/app/api/harness_events.py`、新增 `backend/tests/test_harness_v2_projections.py` 与本文档。）

## 5. 已知限制与后续

- 投影端点按 stream 全量重放，O(事件数)；生产者未主动维护 `trajectory` / `session-list` 快照行（`ChatLedgerService` 只维护 `chat`），行缺失时总是现算。后续可让 run 生产路径在 `run/settled` 后 `put_projection` 落快照。
- 全局会话/Run 列表（跨 stream 聚合）未做，见 §3.3。
- `session_list_fold` 的 `run_status` 只对 run 流（`stream_kind=run` 的 `run/started|settled`）生效；session 与 run 的关联（session_id → run_ids）需要 docs/25 §5 的 correlation 字段查询，本刀未做。
- 未声称 H5 Phase 完成；退出条件见 docs/25 §12 H5。

---

## 原 docs/45 · Harness v2 H6 第一刀：AssemblySnapshot / CapabilityRegistry / effect 撤销

> 状态：本刀完成（**纯内存 / 策略级**），**不声称 H6 Phase 完成** · 2026-11-05
> 上游：[25 · Harness v2 总体设计](25-codehive-harness-v2.md) §7.1（Capability Registry 表）、§7.2（AssemblySnapshot 定位）、§12 Phase H6（842–846）、§11.1 硬不变量
> 对齐目标：docs/25 §12:846 退出条件「新增 provider 不改中央 loop；`dump assembly` 可解释；卸载 provider 后 effect 全撤销」

## 1. 定位与边界

本刀是 H6 的**第一刀**：落地 provider 注册 / 装配快照 / effect 撤销的纯内存切片。

- **纯内存，非 DB**：`CapabilityRegistry` / `EffectLedger` 都是进程内对象，不写任何表、不迁移 schema；进程重启即丢。
- **新增 `assembly.py` 一个文件**：不改 `contracts.py`、`tool_pipeline.py`、`sandbox.py`、任何既有 harness 文件、models/alembic/services/api/前端/`pyproject.toml`。
- **受限 DSL 未做（按 §12 H6 属可选）**：docs/25 §12:843 的「若确有宽扇出/循环需求，增加受限 DSL：只支持声明式 DAG、bounded loop、typed join」本刀未做；RunEngine 已有 bounded loop 语义（docs/38），再次重叠时属可选增强。
- **不做**：真实 settings 装配、DSH 式 HMR、插件市场、ACP、完整 OS 沙箱、远端执行（docs/25 §12:845 均为「再评估、非必交付」）。
- **不声称 H6 退出条件整体达成**：本刀给出的是退出条件三点的**结构级 + 测试级**初步证明，真实 provider（LLM/sandbox/approval）尚未接入注册表（见 §5）。

## 2. 交付物

3 个新建文件，未修改任何既有文件。

| 文件 | 变更 | 内容 |
|---|---|---|
| `backend/app/harness/assembly.py` | 新建 | `ProviderDescriptor` / `AssemblySnapshot`（含 `to_explainable`）/ `ProviderUnavailableError` / `CapabilityRegistry` / `EffectLedger` / `DisposalFailure` |
| `backend/tests/test_harness_v2_assembly.py` | 新建 | 12 个纯本地用例（无 DB / 无网络 / 无 skip） |
| `docs/45-harness-v2-assembly-governance.md` | 新建 | 本文件 |

## 3. 新增 API

```python
@dataclass(frozen=True)
class ProviderDescriptor:
    key: str            # 稳定注册 key，重复注册抛 ValueError
    name: str
    version: str
    provides: tuple[str, ...] = ()   # 能力键声明（llm/embedding/sandbox/approval …）
    notes: str = ""

@dataclass(frozen=True)
class AssemblySnapshot:
    assembly_id: str                  # asm-<config_hash 前 12 位>，确定性
    providers: tuple[ProviderDescriptor, ...]   # 注册序
    config_hash: str                  # 规范化 JSON（sort_keys + 紧凑分隔符）sha256
    enforcement: str                  # 参与 config_hash
    created_at: datetime              # 参与快照、不参与 hash
    providers_key_order: tuple[str, ...]        # 稳定序 = 注册序
    effective_disposed: bool = True   # 撤销未完成时 False（追加式，不遗忘）
    def to_explainable(self) -> str   # dump assembly 语义的可读多行文本

class ProviderUnavailableError(RuntimeError):
    key: str                          # 缺失的能力键
    name: str                         # 能力完全无人提供时为空串

@dataclass(frozen=True)
class DisposalFailure:
    key: str; error_type: str; message: str

class CapabilityRegistry:             # 纯内存
    def register(descriptor, *, abilities: dict[str, Callable[[], Any]] | None,
                 disposer: Callable[[], None] | None) -> None: ...
    def unregister(key, *, run_disposer: bool = True) -> None: ...
    def resolve(ability_key: str) -> Callable[[], Any]: ...
    def snapshot(*, enforcement: str = "full") -> AssemblySnapshot: ...
    @property
    def disposal_failures(self) -> tuple[DisposalFailure, ...]: ...
    def has_provider(self, key: str) -> bool: ...

class EffectLedger:
    def register(key: str, disposer: Disposer) -> None: ...   # 同名 key 覆盖
    async def run_disposers(self) -> dict:                     # LIFO
        # {"disposed": [key, ...], "failed": [{"key","error_type","message"}, ...]}
```

## 4. 语义

### 4.1 声明面 / 实现面与 fail-closed 解析

| 语义点 | 决定 | 测试 |
|---|---|---|
| `provides`（声明面） | 只进入 snapshot / `to_explainable` 的能力映射，供解释与审计 | `test_to_explainable_contains_keys_capabilities_and_hash` |
| `abilities`（实现面） | `resolve` 只认它：有工厂才算提供，可实例化 | `test_register_and_resolve_happy_path` |
| 重复注册同 key | 抛 `ValueError`，且不破坏原状态 | `test_register_and_resolve_happy_path` |
| resolve 未知能力 | **fail-closed**：抛 `ProviderUnavailableError`（未被任何 provider 捕获为默认实现），不静默退化 | `test_resolve_unknown_ability_fails_closed` |
| 多 provider 同能力 | **最新注册者胜**：按注册序取最后命中工厂；可被再次覆盖、不回退旧实现 | `test_latest_registrant_wins_for_same_ability` |
| `resolve` 副作用 | 零：返回工厂 callable 本身，实例化由调用方触发（`resolve` 时工厂未执行） | `test_register_and_resolve_happy_path` |

### 4.2 卸载与撤销失败

`unregister` 先**移除 provider**（含实现面工厂），再运行 disposer：

| 情形 | 行为 | 测试 |
|---|---|---|
| 正常 disposer | 执行恰好 1 次，provider 移除，`disposal_failures` 为空 | `test_unregister_runs_disposer_exactly_once` |
| disposer 抛异常 | **不阻断 unregister**：吞掉异常（不外抛）、provider 已移除、失败追加进 `disposal_failures`（key/类型/消息原文）；此后 `snapshot().effective_disposed == False` 持续为真（账本不遗忘） | `test_disposer_failure_does_not_block_unregister` |
| `run_disposer=False` | 显式跳过撤销、副作用所有权转移，不算失败、不写账本 | `test_unregister_with_run_disposer_false_skips_disposal` |
| 未知 key | 抛 `KeyError` | `test_unregister_runs_disposer_exactly_once` |

### 4.3 快照确定性与 dump assembly

- `config_hash` payload = 规范化 JSON（`sort_keys` + `(",",":")`），含 providers（注册序展开 key/name/version/provides/notes）、`enforcement`、`disposal_failures` key 列表；`created_at` 不参与。
- 同一注册状态两次 `snapshot()` 的 `config_hash` / `providers_key_order` / `assembly_id` 相同（`test_snapshot_is_deterministic_and_changes_on_new_provider`）；新增 provider 后 hash 变化、key 追加到稳定序末尾。
- `to_explainable()` 结构：元信息（assembly_id/enforcement/config_hash/created_at/effective_disposed）、`providers:` 列表、`capabilities:` 能力 → provider 映射（声明面 `provides`，多者标注最新注册者胜出）。

### 4.4 EffectLedger

按注册**逆序（LIFO）**释放；先快照条目再逆序执行，避免执行期间注册变化干扰遍历序；单个 disposer 失败只进 `failed` 列表，其余照常；同名 key 覆盖（与 resolve「最新注册者胜」口径一致）；账本不清空（是否可重复释放由 disposer 自身的幂等性负责）。测试：`test_effect_ledger_runs_lifo_and_collects_failures`、`test_effect_ledger_latest_registrant_replaces_key`。

### 4.5 退出条件的证明方式

| 退出条件（docs/25 §12:846） | 本刀证明 |
|---|---|
| 新增 provider 不改中央 loop | 结构性事实：`assembly.py` 无任何运行时 loop，`resolve` 是对注册表的一次性查询；测试级间接证明 `test_new_providers_do_not_change_resolve_external_behavior`（注册 5 个 provider 前后 `resolve("llm")` 外部行为不变，且注册本身不实例化任何组件） |
| `dump assembly` 可解释 | `to_explainable` 多行文本含 provider 列表 + 能力映射 + hash；测试逐行断言 |
| 卸载 provider 后 effect 全撤销 | disposer 计数测试 + 撤销失败不阻断卸载又不遗忘的测试；EffectLedger LIFO 全释放 |

## 5. 验证命令（原样输出与 exit code）

> 均在 `backend/` 下运行；`uv run` 前置 `$env:UV_CACHE_DIR = Join-Path $env:TEMP 'codehive-r12-assembly-uv-cache'`（绕开裸 `uv run` 的 `os error 5`）。

**命令 1**：`uv run pytest -q tests/test_harness_v2_assembly.py -rs`

```console
............                                                             [100%]
[exit code: 0]
```

12 用例，无 skip（`-rs` 下无 skip 摘要输出）。

**命令 2**：`uv run pytest -q tests/test_harness_v2_assembly.py tests/test_harness_v2_tool_pipeline.py`

```console
.............................................................             [100%]
[exit code: 0]
```

**命令 3**：`uv run ruff check app/harness/assembly.py tests/test_harness_v2_assembly.py`

```console
All checks passed!
[exit code: 0]
```

**命令 4**：`git status --short`

注：共享工作区里还有其他并行任务的既有改动（README/docs/服务层等，非本刀产物）。本刀只新增以下三处：`backend/app/harness/assembly.py`（在整体 untracked 的 `app/harness/` 目录内）、`backend/tests/test_harness_v2_assembly.py`、`docs/45-harness-v2-assembly-governance.md`；对第 4 节交付物之外**零改动、零删除**。

```console
 M ../README.md
 M app/kb/retrieval.py
 M app/main.py
 M app/models/__init__.py
 M app/services/chat/answer.py
 M app/services/chat/prepare.py
 M app/services/chat/stream.py
 M app/services/chat/types.py
 M tests/test_chat_contract.py
 M ../docs/00-index.md
 M ../docs/06-multi-agent.md
?? alembic/versions/a7d3f9c1e5b8_add_knowledge_and_command_tables.py
?? alembic/versions/c4e8b2f6a1d9_add_approval_requests.py
?? alembic/versions/e5b0c9d2a7f1_add_run_and_assembly_tables.py
?? alembic/versions/f1c8e3a5d7b2_add_ledger_persistence.py
?? app/api/harness_events.py
?? app/harness/
?? app/models/approval.py
?? app/models/knowledge.py
?? app/models/ledger.py
?? app/models/runs.py
?? app/services/chat/ledger_hook.py
?? tests/fixtures/
?? tests/test_harness_v2_approval_store.py
?? tests/test_harness_v2_assembly.py
?? tests/test_harness_v2_chat_ledger.py
?? tests/test_harness_v2_chat_ledger_hook.py
?? tests/test_harness_v2_contracts.py
?? tests/test_harness_v2_evidence_adapter.py
?? tests/test_harness_v2_knowledge.py
?? tests/test_harness_v2_knowledge_invariants.py
?? tests/test_harness_v2_knowledge_tables.py
?? tests/test_harness_v2_ledger.py
?? tests/test_harness_v2_ledger_repository.py
?? tests/test_harness_v2_ledger_store.py
?? tests/test_harness_v2_presets.py
?? tests/test_harness_v2_run_engine.py
?? tests/test_harness_v2_run_governance.py
?? tests/test_harness_v2_sandbox.py
?? tests/test_harness_v2_sse_compat.py
?? tests/test_harness_v2_tool_pipeline.py
?? ../docs/25-codehive-harness-v2.md
?? ../docs/26-harness-v2-h0-contract-freeze.md
?? ../docs/27-harness-v2-d07-adr-proposal.md
?? ../docs/28-harness-v2-h1-h2-slices.md
?? ../docs/29-harness-v2-h2-persistence-slice.md
?? ../docs/30-harness-v2-h1-invariants-slice.md
?? ../docs/31-harness-v2-h1-evidence-adapter-slice.md
?? ../docs/32-harness-v2-knowledge-and-command-tables.md
?? ../docs/33-harness-v2-ledger-repository.md
?? ../docs/34-harness-v2-command-inbox-and-chat-ledger.md
?? ../docs/35-harness-v2-h3-tool-pipeline-slice.md
?? ../docs/36-harness-v2-follow-page-and-sse-compat.md
?? ../docs/37-harness-v2-persistent-approval.md
?? ../docs/38-harness-v2-graph-compiler-and-run-engine.md
?? ../docs/39-harness-v2-sandbox-and-apply-gate.md
?? ../docs/40-harness-v2-chat-ledger-hook.md
?? ../docs/41-harness-v2-h4-governance.md
?? ../docs/42-harness-v2-preset-mapping.md
?? ../docs/43-test-hygiene-chat-ledger-cleanup.md
[exit code: 0]
```

## 6. 受限 DSL 未做声明

docs/25 §12:843 的受限 DSL（声明式 DAG、bounded loop、typed join）**本刀未做**——按 §12 H6 属可选交付，且 docs/38 的 RunEngine 已承载 bounded loop 语义；本刀不重复实现、不声称覆盖。同样未做：插件市场、ACP、完整 OS 沙箱、远端执行、真实 settings 装配、DSH 式 HMR。

## 7. 未落地边界（不声称 H6 Phase 完成）

- `CapabilityRegistry` / `EffectLedger` 纯内存：未持久化（无 `assembly 表` / migration），进程重启即丢。
- 未接 docs/25 §7.1 表中的真实 provider（OpenAI-compatible/DeepSeek/Ollama、hash embedding、subprocess/docker sandbox、browser/never approval 等）；当前所有 provider 都是测试注入的工厂。
- `enforcement` 是快照上的自由口径字符串，未从 real settings / ExecutionPolicy 推导。
- 「新增 provider 不改中央 loop」的证明是结构事实 + resolve 外部行为不变测试；RunEngine / ToolPipeline 尚未实际经由本注册表取 provider（无既有文件改动，后续刀接入）。

---

## 原 docs/46 · Harness v2 §9.1 收尾：run_specs / run_nodes / workspace_changes / assembly_runs 四表 + 迁移（阶段记录）

> 状态：本刀完成（**4 张表的 ORM + 单条 Alembic 迁移已真实升级本机 Postgres + 静态一致性校验 + sqlite 往返 + 真实 PG 往返**），**不声称 H4/H6 Phase 完成** · 2026-11-06
> 上游：[25 · Harness v2 总体设计](25-codehive-harness-v2.md) §9.1 / §9.3 / §11.1(I1)、[32 · 剩余数据表 ORM + 迁移](32-harness-v2-knowledge-and-command-tables.md)、[37 · 持久审批](37-harness-v2-persistent-approval.md)

## 1. 定位与边界

docs/25 §9.1 规划 11 张新表。本刀补齐最后 4 张（此前 `ledger_events` / `projection_snapshots` 走 `f1c8e3a5d7b2`，`knowledge_snapshots` 等 5 张走 `a7d3f9c1e5b8`，`approval_requests` 走 `c4e8b2f6a1d9`）：

| 表 | 归属 | 本刀 |
|---|---|---|
| `run_specs` | H4 RunEngineCore 冻结图（I1） | ✅ 本刀 |
| `run_nodes` | H4 site/instance | ✅ 本刀 |
| `workspace_changes` | H4/H5 落盘审计 | ✅ 本刀 |
| `assembly_runs` | H4/H6 可解释装配 | ✅ 本刀 |

边界：

- **只做表结构 + 迁移文件 + 表契约测试**。不接 repository / service 层；`run_engine` 落库不接进这些表（engine 的落库是后续刀）。
- 与 docs/32 的刀不同，**本刀真实 Postgres 已被升级到新 head**：本地 PG 可用，`database_ready` 夹具在测试运行中调用 `init_db()` → `upgrade_database()`，`e5b0c9d2a7f1` 实际执行（这是任务书声明的预期行为），并用 `uv run alembic current` 复核（见 §4 命令 4）。
- **不声称 H4/H6 Phase 完成**：`run_specs`/`run_nodes` 还没有读写代码，RunEngineCore 的落库路径未接；`assembly_runs` 无装配服务。
- 未执行任何 git 写操作、未删除任何既有文件、未清理工作区；未改 `models/knowledge.py` / `ledger.py` / `approval.py`、`app/harness/*`、业务/API/前端、`alembic/env.py`、`tests/conftest.py`、`pyproject.toml`、`docs/25`–`docs/45`、`README.md`、`docs/00-index.md`、`docs/06-multi-agent.md`。

## 2. 交付物（恰好 5 个文件）

| # | 类型 | 路径 | 说明 |
|---|---|---|---|
| 1 | 新建 | `backend/app/models/runs.py` | 4 个 ORM 模型：`RunSpecRecord` / `RunNodeRecord` / `WorkspaceChangeRecord` / `AssemblyRunRecord` |
| 2 | **只追加** | `backend/app/models/__init__.py` | 追加 1 条 `from app.models.runs import (...)` 与 `__all__` 末尾 4 个名字；既有行逐字未动 |
| 3 | 新建 | `backend/alembic/versions/e5b0c9d2a7f1_add_run_and_assembly_tables.py` | 单条 revision，`down_revision = 'c4e8b2f6a1d9'`（当时的唯一 head） |
| 4 | 新建 | `backend/tests/test_harness_v2_run_tables.py` | 16 个用例：静态契约 + 迁移校验 + sqlite 往返 + 真实 PG 往返 |
| 5 | 新建 | `docs/46-harness-v2-run-and-assembly-tables.md` | 本文件 |

## 3. 表结构契约（与 ORM / 迁移逐列一致）

通用规则与 docs/32 §3 相同：只用 `Uuid` / `String` / `Integer` / `Boolean` / `JSON` / `DateTime(timezone=True)`；无外键；主键 `id UUID` Python 侧 `default=new_uuid`；混入列 `server_default=now()`；具名唯一约束与具名索引。

### 3.1 `run_specs`（`RunSpecRecord`，`Base, CreatedAtMixin`）

| 列 | 类型 | 可空 | 默认 | 说明 |
|---|---|---|---|---|
| `id` | `Uuid` | 否 | `new_uuid` | 主键 |
| `spec_id` | `String` | 否 | — | 业务键，唯一（I1：一个 Run 只绑一个冻结 RunSpec） |
| `run_id` | `String` | 否 | — | 归属 Run |
| `preset` | `String(16)` | 否 | — | `single` / `fixed` / `auto` 等 |
| `workspace_id` | `Uuid` | **是** | — | 无外键 |
| `session_id` | `Uuid` | **是** | — | 无外键 |
| `snapshot_id` | `String` | **是** | — | 活动知识库代 |
| `policy_id` | `String` | **是** | — | 冻结 Policy |
| `frozen_spec` | `JSON` | 否 | — | `RunSpec.model_dump(mode="json")` 冻结，落库不改写 |
| `content_hash` | `String(64)` | 否 | — | 冻结图 sha256 |
| `frozen_at` | `DateTime(tz)` | **是** | — | 冻结时刻 |
| `superseded_by` | `String` | **是** | — | 后继 `spec_id`（amend/supersede 只记后继，不改旧行） |
| `created_at` | `DateTime(tz)` | 否 | `now()` | 混入 |

约束与索引：`uq_run_specs_spec_id UNIQUE (spec_id)`；`ix_run_specs_run (run_id)`。

### 3.2 `run_nodes`（`RunNodeRecord`，`Base, TimestampMixin`）

| 列 | 类型 | 可空 | 默认 | 说明 |
|---|---|---|---|---|
| `id` | `Uuid` | 否 | `new_uuid` | 主键 |
| `run_id` | `String` | 否 | — | 归属 Run |
| `node_id` | `String` | 否 | — | site（图中节点） |
| `instance_id` | `String` | 否 | — | instance（bounded loop 每次成新行，不覆盖） |
| `status` | `String(16)` | 否 | `"pending"` | 节点状态 |
| `spec_id` | `String` | **是** | — | 节点使用的冻结 spec 引用 |
| `policy_id` | `String` | **是** | — | 节点生效的 Policy |
| `budget` | `JSON` | 否 | `dict` | 节点预算计数 |
| `usage` | `JSON` | 否 | `dict` | 节点用量计数 |
| `result_artifact_id` | `String` | **是** | — | 节点产物引用（正文走 `artifacts.`） |
| `error` | `String` | **是** | — | 失败原因摘要 |
| `updated_at` | `DateTime(tz)` | 否 | `now()` | 混入（**列序在 `created_at` 之前**，见 3.5） |
| `created_at` | `DateTime(tz)` | 否 | `now()` | 混入 |

约束与索引：`uq_run_nodes_instance UNIQUE (run_id, node_id, instance_id)`（复合键）；`ix_run_nodes_run (run_id, node_id)`。

### 3.3 `workspace_changes`（`WorkspaceChangeRecord`，`Base, CreatedAtMixin`）

| 列 | 类型 | 可空 | 默认 | 说明 |
|---|---|---|---|---|
| `id` | `Uuid` | 否 | `new_uuid` | 主键 |
| `change_id` | `String` | 否 | — | **幂等键**，唯一 |
| `run_id` | `String` | **是** | — | 产生改动的 Run |
| `patch_id` | `String` | **是** | — | 对应 patch（正文走 `artifacts.`，不存内容） |
| `workspace_id` | `Uuid` | **是** | — | 无外键 |
| `applied_seq` | `Integer` | **是** | — | 应用到工作区的序号 |
| `file_paths` | `JSON` | 否 | `list` | 被改动文件路径列表；**不存内容** |
| `content_hash` | `String(64)` | **是** | — | 改动内容摘要 |
| `created_at` | `DateTime(tz)` | 否 | `now()` | 混入 |

约束与索引：`uq_workspace_changes_change_id UNIQUE (change_id)`；`ix_workspace_changes_run (run_id)`。

### 3.4 `assembly_runs`（`AssemblyRunRecord`，`Base, CreatedAtMixin`）

| 列 | 类型 | 可空 | 默认 | 说明 |
|---|---|---|---|---|
| `id` | `Uuid` | 否 | `new_uuid` | 主键 |
| `assembly_id` | `String` | 否 | — | 业务键，唯一 |
| `profile` | `String(32)` | 否 | `"default"` | 装配档位 |
| `providers` | `JSON` | 否 | `list` | provider/模型档位引用 |
| `config_hash` | `String(64)` | 否 | — | 装配结果指纹（可复算对账） |
| `enforcement` | `String(16)` | 否 | `"full"` | `full` / `partial` 等 |
| `created_at` | `DateTime(tz)` | 否 | `now()` | 混入；索引 `ix_assembly_runs_created` 就建在其上 |

约束与索引：`uq_assembly_runs_assembly_id UNIQUE (assembly_id)`；`ix_assembly_runs_created (created_at)`。

### 3.5 关于 `run_nodes` 的列序（同 docs/32 §3.6 的口径）

`TimestampMixin` 自带 `updated_at`、父类 `CreatedAtMixin` 提供 `created_at`；declarative 按 MRO 正序收集混入列，所以带 `TimestampMixin` 的表真实列序恒为 `... updated_at, created_at`。本刀迁移 `run_nodes` 照实写 `updated_at` 在前（与 docs/32 的 `knowledge_snapshots` 及 `a7d3f9c1e5b8` 迁移同一口径），测试 `test_migration_matches_orm_metadata_column_by_column` 按元组顺序逐列锁定，任何一侧漂移都会红。

## 4. 验证（原样输出与 exit code）

环境：Windows PowerShell 7（`pwsh`），工作目录 `backend/`。裸 `uv run` 在沙箱报 `os error 5`，每条命令同一次调用里先设置仓库外缓存：

```powershell
$env:UV_CACHE_DIR = Join-Path $env:TEMP 'codehive-r13-runs-uv-cache'
```

以下均为真实运行结果；其中命令 1 的第一次运行暴露了 1 处 sqlite 时区断言缺陷，修正后重跑（缺陷与修正见 §4.1）。

### 命令 1（本刀测试文件，第一次运行，含 1 处真实失败）

```powershell
uv run pytest -q tests/test_harness_v2_run_tables.py -rs
```

原样输出：

```text
............F...                                                         [100%]
================================== FAILURES ===================================
__________________________________ test_rows_roundtrip_through_sqlite ____________________
E           assert datetime.datetime(2026, 11, 6, 8, 0) == datetime.datetime(2026, 11, 6, 8, 0, tzinfo=datetime.timezone.utc)
```

`exit code: 1`（1 failed）。失败点：sqlite 回读 `frozen_at` 丢失 tzinfo（naive datetime），我直接比较 aware/naive 两个 datetime。**这刀次运行同时首次触发了 `init_db()` 对本机 Postgres 的真实迁移升级。**

### 命令 1（同一命令，修正后重跑）

```powershell
uv run pytest -q tests/test_harness_v2_run_tables.py -rs
```

原样输出：

```text
................                                                         [100%]
```

`exit code: 0`。因 `pyproject.toml` `addopts = "-q"` 与命令行 `-q` 叠加成 `-qq` 无汇总行，去掉多余 `-q` 重跑同一文件：

```text
................                                                         [100%]
16 passed in 0.40s
```

`exit code: 0`（**16 passed, 0 failed**；`-rs` 无任何 skip 汇总行，全部真实执行）。

补充单项证据（真实 PG 用例确实执行、非静默跳过）：

```powershell
uv run pytest -v "tests/test_harness_v2_run_tables.py::test_spec_and_node_rows_roundtrip_through_postgres" -rs
```

```text
tests\test_harness_v2_run_tables.py .                                    [100%]

============================== 1 passed in 0.35s ==============================
```

### 命令 2（全量 harness 回归）

```powershell
uv run pytest tests/ -k "harness_v2" -rs
```

原样输出：

```text
........................................................................ [ 22%]
........................................................................ [ 45%]
........................................................................ [ 67%]
........................................................................ [ 90%]
...............................                                          [100%]
============================== warnings summary ===============================
.venv\Lib\site-packages\fastapi\testclient.py:1
  D:\Develop\Code project\agent_develop\CodeHive\backend\.venv\Lib\site-packages\fastapi\testclient.py:1: StarletteDeprecationWarning: Using `httpx` with `starlette.testclient` is deprecated; install `httpx2` instead.
    from starlette.testclient import TestClient as TestClient  # noqa

-- Docs: https://docs.pytest.org/en/stable/how-to/capture-warnings.html
319 passed, 556 deselected, 1 warning in 4.28s
```

（该输出经重跑并落盘逐字核对；本会话第一次同命令显示 `319 passed, 556 deselected, 1 warning in 4.31s`，结果一致。）

`exit code: 0`（**319 passed, 0 failed**；含 `test_harness_v2_run_tables.py` 16 条）。warning 来自既有依赖（fastapi/starlette），与本刀无关。

### 命令 3（ruff）

```powershell
uv run ruff check app/models/runs.py app/models/__init__.py alembic/versions/e5b0c9d2a7f1_add_run_and_assembly_tables.py tests/test_harness_v2_run_tables.py
```

原样输出：

```text
All checks passed!
```

`exit code: 0`（只检查本刀交付的 4 个文件）。

### 命令 4（alembic heads / check / current）

```powershell
uv run alembic heads
```

```text
e5b0c9d2a7f1 (head)
```

`exit code: 0`。**唯一 head = 本刀新 rev**（`c4e8b2f6a1d9` 已成为它的 parent，无分叉）。

```powershell
uv run alembic check
```

```text
No new upgrade operations detected.
```

`exit code: 0`（stderr 有 INFO 级 configurator 日志，属正常输出）。说明本机真实 Postgres 的实际 schema 与 ORM metadata 一致——这也是「迁移已真实执行且逐列正确」的在线证据。

```powershell
uv run alembic current
```

```text
e5b0c9d2a7f1 (head)
```

`exit code: 0`。本机 `alembic_version` 已在新 head：确认 `init_db()`（由测试 `database_ready` 夹具触发）已把库真实升级，四张表已在真实 PG 创建，本刀无需（也从未手动执行）`alembic upgrade head`。

### 命令 5（`git status --short`，只读）

在仓库根目录执行，原样输出（节选与本刀相关的部分；完整输出含此前切片的既有未提交成果）：

```text
 M README.md
 M backend/app/kb/retrieval.py
 M backend/app/main.py
 M backend/app/models/__init__.py
 ...
?? backend/alembic/versions/a7d3f9c1e5b8_add_knowledge_and_command_tables.py
?? backend/alembic/versions/c4e8b2f6a1d9_add_approval_requests.py
?? backend/alembic/versions/e5b0c9d2a7f1_add_run_and_assembly_tables.py
?? backend/tests/test_harness_v2_run_tables.py
?? backend/app/models/runs.py
?? docs/46-harness-v2-run-and-assembly-tables.md
...
```

`exit code: 0`。本刀新增/修改恰好 5 个路径：`?? backend/alembic/versions/e5b0c9d2a7f1_...py`、`?? backend/app/models/runs.py`、`?? backend/tests/test_harness_v2_run_tables.py`、`?? docs/46-...md`，加上 ` M backend/app/models/__init__.py`（只追加）。其余 ` M` / `??` 为工作区原有的未提交成果（H0–H4 前序切片与并行切片，如 `docs/45`、`test_harness_v2_assembly.py`、`app/main.py` 等），均非本刀产生。全程未 `git add` / `commit` / `stash` / `clean` / `checkout` / `reset`，未删除任何文件。

### 4.1 本刀内部修正（不是越界）

命令 1 首跑暴露我自己的断言缺陷：sqlite 方言回读 `DateTime` 是 **naive** datetime（无 tzinfo），我直接拿它与写入时的 aware datetime 相等比较，必红。修正为归一化比较（aware 原样 astimezone、naive 补 UTC 再比对墙钟），只改本刀新建的测试文件一处断言，**未改任何 ORM / 迁移 / 其它文件**。修正后 16/16 全绿。

## 5. 测试内容（16 个用例，全部真实 pass、无 skip）

| # | 用例 | 断言点 |
|---|---|---|
| 1 | `test_declared_columns_match_contract` | 4 张表列名集合与列序逐一对齐契约 |
| 2 | `test_unique_constraints_are_named_and_complete` | 4 个具名唯一约束（含 `run_nodes` 复合键 `(run_id, node_id, instance_id)`） |
| 3 | `test_every_column_nullability_matches_contract` | 全量 42 列（13+13+9+7）可空性 |
| 4 | `test_only_cross_dialect_column_types_are_used` | 精确类型白名单 `type(col.type) in (Uuid, String, Integer, Boolean, JSON, DateTime)`（防 JSONB 子类） |
| 5 | `test_column_types_lengths_and_timezone_match_contract` | 逐列类型 + `String` 长度（16/32/64）+ `DateTime.timezone is True` |
| 6 | `test_indexes_match_contract` | 4 条索引的名称、列序、`unique=False` |
| 7 | `test_models_package_exports_new_records` | `app.models.__all__` 与属性导出指向同一类（锁住「只追加」生效） |
| 8 | `test_migration_revision_is_chained_and_callable` | importlib 加载迁移；`walk_revisions()` 链断言（**与 head 脱钩**，无 `get_heads()[0]`）；`down_revision='c4e8b2f6a1d9'` |
| 9 | `test_migration_matches_orm_metadata_column_by_column` | AST 解析 `upgrade()` 与 ORM metadata 逐列等值（列序/可空/server_default/唯一约束） |
| 10 | `test_migration_indexes_match_orm_metadata` | 4 条迁移索引与 `Table.indexes` 完全相等 |
| 11 | `test_migration_orders_tables_then_their_indexes_and_reverses_on_downgrade` | 4 张表按契约顺序创建、索引紧跟所属表、`downgrade()` 严格逆序 |
| 12 | `test_migration_source_mentions_every_table_and_column` | 迁移正文出现全部表名与列名（字符串级兜底） |
| 13 | `test_rows_roundtrip_through_sqlite` | `sqlite://` 只建这 4 张表；各插 1 行、换 Session 回读，JSON（frozen_spec/budget/usage/file_paths/providers）与 UUID/时间戳往返 |
| 14 | `test_column_defaults_apply_on_insert` | 默认值真实生效：`status="pending"`、`budget/usage={}`、`file_paths=[]`、`profile="default"`、`providers=[]`、`enforcement="full"`；可空列回读 `None` |
| 15 | `test_unique_keys_reject_duplicates` | 4 个唯一键各真实触发一次 `IntegrityError`（含 `run_nodes` 复合键；回滚后表内仍 1 行） |
| 16 | `test_spec_and_node_rows_roundtrip_through_postgres` | 真实 PG：`run_specs` + `run_nodes` 各 1 行换 Session 回读；唯一 id + finally 清理 |

未做第 17 用例（真实 PG 唯一约束冲突）：sqlite 已覆盖同样约束，真实 PG 上会撞同一约束，为避免向开发库抛异常事务省略（列于 §6）。

## 6. 明确未完成 / 已知边界

1. **未接 repository / service 层**：`run_specs` / `run_nodes` 无读写代码；RunEngineCore（docs/38）与 `assembly`（docs/45）的落库路径未接进这 4 张表——engine 落库是后续刀。
2. **真实 PG 唯一约束冲突未单独触发**（sqlite 组已覆盖同约束）。
3. **`downgrade()` 未在真实库演练**（不做 SQL 离线编译；顺序由用例 11 结构化断言）。
4. **未声称 H4/H6 Phase 完成**：I1 的「一个 Run 只绑一个回写时的冻结 spec」还需要 engine 侧读写与测试锁住；`workspace_changes` / `assembly_runs` 目前只有表。

## 7. 自审

- 刀次运行 16 用例全部真实执行（`-rs` 无 skip）：命令 1 首跑即由用例 16 的 `database_ready` 夹具触发 `init_db()`，对本机 Postgres **真实执行**了迁移；`alembic current` 复核为 `e5b0c9d2a7f1`（head），不是自报的对照（未升级库时用例 16 无法建成表，直接失败/跳过）。
- 链断言使用 `script.walk_revisions()`，文件中**没有** `get_heads()[0]` / `NEW_REVISION in script.get_heads()` 写法；后续新迁移追加不会误红。
- 越界检查：交付恰好 5 个文件；`__init__.py` 只追加既有的 import 区与 `__all__` 尾部，既有行不动；未改 `knowledge.py`/`ledger.py`/`approval.py`/`harness/*`/`env.py`/`conftest.py`/`pyproject.toml`/`docs/25`–`docs/45`/`README.md`/`docs/00-index.md`/`docs/06-multi-agent.md`；未建其它表；未做 git 写操作；未删除文件；未清理工作区。
- 已知弱校验：AST 静态比对不替代 `compare_metadata`（但 `alembic check` 在真实库上给出了「No new upgrade operations detected」的在线一致性证据）；索引只验证存在与列序，未验证执行计划。

---

## 原 docs/47 · Harness v2 H1/H2 退出条件补证：重放一致性 + 真实 /chat 端到端（stub LLM）

> 状态：DONE。本刀只新增测试并把证据如实写档；**不声称 H1/H2 Phase 完成**——按 docs/25 §12 的完整退出条件，H1 的「K1–K7 全有测试」与 H2 的「follow/page 与 Browser SessionClient」等证据版图另有切片覆盖，本刀只补其中两条：重放一致性（A 组）与真实 `/chat` 链路的事件/投影持久化（B 组）。· 2026-11-06
> 上游：[25 · Harness v2 总体设计](25-codehive-harness-v2.md) §12:812/819、§6.1/§6.2；参照 [31 · H1 第 2 刀 EvidencePack 接入](31-harness-v2-h1-evidence-adapter-slice.md)、[34 · Chat ledger](34-harness-v2-command-inbox-and-chat-ledger.md)、[43 · 测试数据卫生](43-test-hygiene-chat-ledger-cleanup.md)（清理口径）。

## 1. 定位与范围

lead 下发的任务指令：「H1/H2 退出条件补证：重放一致性 + 真实 /chat 端到端（stub LLM）」；明确要求测试层补证、不改产品代码、不做引用质量提升、不做真实 LLM。

docs/25 的退出条件原文：

- **H1**（§12:812）：「同一 query + snapshot 重放一致；K1–K7 全有测试；旧 /chat 引用结果不退化」；
- **H2**（§12:819）：「删除 projection 后重放一致；断线/gap/generation 测试通过；v1 SSE 逐字段兼容」。

本刀落地的证据映射见 §5；其中「同一 query + snapshot 重放一致」由 A1/A2 纯函数用例证明，「删除 projection 后重放一致」由 A3 真实 PG 用例证明，「旧 /chat 引用结果不退化」承接 docs/31（R9 口径）与 docs/43（回归），本刀不重复声称。

## 2. 交付物（2 个新建文件，0 个既有文件改动）

| 文件 | 内容 |
|---|---|
| `backend/tests/test_harness_v2_replay_e2e.py` | 5 个用例：A1/A2 纯函数重放一致性 + A3 真实 PG 投影重放重建 + B4/B5 真实 `/chat` 端到端（stub LLM） |
| `docs/47-harness-v2-replay-and-e2e.md` | 本文件 |

**未建 `backend/app/harness/replay.py`（默认不建，lead 授权范围内裁决）**：理由——重放断言所需的全部能力已由已验收的公共 API 承载：`EvidencePack` 全量 JSON 相等走 `_build_chat_evidence_pack` 两次调用即可比较；投影侧 `LedgerStore.verify_projection_consistency` / `rebuild_projection` 就是「重放一致性」的产品语义本体（ledger_store.py:176-210），为它们再写一层包装函数只会多出一条与被测语义重复的间接层，反而削弱「测的就是产品函数」的直接性。0 个产品文件改动（`app/**` 全未碰）。

## 3. 测试方法：stub 点与真实点

stub 手法**复制粘贴**自 `tests/test_chat_contract.py`（`_stub_gateway` / `_setup_active_index` 的等价实现，不 import 其私有函数、不改该文件）；清理口径复用 `tests/test_harness_v2_chat_ledger_hook.py` / docs/43（逐 `stream_id` 删除两张 ledger 表行，不做全表删除）。

| 用例 | stub 点（假） | 真实点（真） |
|---|---|---|
| A1 `test_same_query_same_snapshot_replays_identical_pack` | 无 LLM、无 DB；monkeypatch `app.harness.knowledge.datetime` 为固定时刻 | `_build_chat_evidence_pack`（真实派生函数）、`build_query_plan`、`build_evidence_pack`、`_fallback_artifact_hash` 兜底 |
| A2 `test_different_query_changes_identity` | 同上（只镜像 `prepare.py:343` 的 `sha256(f"{snapshot_id}:{question}")[:16]` 派生） | 同上 |
| A3 `test_pack_replay_matches_projection_rebuild` | 无（事件内容是固定文本） | 真实 Postgres：`LedgerStore.append` × 4（2 轮 `chat_turn_events`）、`put_projection`、`verify_projection_consistency→True`、`rebuild_projection` 逐字段一致、乱序窗口重放一致（`registry.replay` 内部按 seq 排序，ledger.py:103） |
| B4 `test_chat_e2e_persists_ledger_events_and_projection` | LLM：`chat_answer.LLMGateway` 换成 stub（固定回答）；`Cite`/检索在空索引上自然退化 | **DB 真、业务路径全真**：`prepare_chat`（只包了捕获 wrapper，不改变行为）→ 非流式 `answer_question` → `_save_assistant` 提交 → `record_turn_safely(commit=True)` 独立提交 → 开**新 `SessionLocal` 会话**读回 ledger 事件 / `chat` 投影 / messages / conversation |
| B5 `test_chat_e2e_second_turn_appends` | 同 B4（共享队列为第二轮换固定文本） | 同 B4，同会话第二轮：4 条事件、`last_seq==4`、`messages` 4 条 |

工程要点（如实记录）：

- **pyproject `addopts=-q` 叠加**：命令按任务规定统一用 `pytest -o addopts=""`（或去掉 `-q`），避免 `-q` 叠成 `-qq`。
- 日志中两次出现的 `WARNING app.services.chat.prepare:prepare.py:408 memory retrieval failed` 是 `memory_v2` 检索在测试环境下的既有告警路径（被 prepare 内部消化，与本刀断言无关），照实记录。

## 4. 验证（原样输出与 exit code）

环境：Windows / Python 3.12.15；真实本地 Postgres；uv 前置 `$env:UV_CACHE_DIR = Join-Path $env:TEMP 'codehive-r15-e2e-uv-cache'`；`uv run` 在 `backend/` 下执行。

### 命令 1：`uv run pytest -o addopts="" tests/test_harness_v2_replay_e2e.py -rs`

```text
============================= test session starts =============================
platform win32 -- Python 3.12.15, pytest-9.2.0, pluggy-1.7.0
rootdir: D:\Develop\Code project\agent_develop\CodeHive\backend
configfile: pyproject.toml
plugins: anyio-4.15.1, asyncio-1.4.1, cov-7.1.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=function, asyncio_default_test_loop_scope=function
collected 5 items

tests\test_harness_v2_replay_e2e.py .....                                [100%]

============================== 5 passed in 2.77s ==============================
[exit: 0]
```

汇总行：**5 passed, 0 failed, 0 skipped**。`-rs` 没有任何 skip 需要说明（本地 Postgres 可用，`database_ready` 未触发 skip）。

开发过程中的唯一一次失败与修复（如实记录）：首版 B5 用 `AsyncMock(side_effect=[两轮文本])`，但 `answer_question` **每轮新建 gateway 实例**，副作用队列被重置导致两轮拿到同一文本，`assert second_stub in second.content` 失败（`4 passed, 1 failed`，exit 1）；改为 `_wire_stub_llm` 内共享队列（每次 gateway 构造弹出一个文本，耗尽后重复末位）后 5 passed。产品代码零改动。

### 命令 2（回归）：`uv run pytest -rs -o addopts="" tests/test_harness_v2_chat_ledger_hook.py tests/test_chat_contract.py tests/test_harness_v2_chat_ledger.py tests/test_harness_v2_ledger_repository.py`

```text
============================= test session starts =============================
platform win32 -- Python 3.12.15, pytest-9.2.0, pluggy-1.7.0
rootdir: D:\Develop\Code project\agent_develop\CodeHive\backend
configfile: pyproject.toml
plugins: anyio-4.15.1, asyncio-1.4.1, cov-7.1.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=function, asyncio_default_test_loop_scope=function
collected 28 items

tests\test_harness_v2_chat_ledger_hook.py .......                        [ 25%]
tests\test_chat_contract.py ......                                       [ 46%]
tests\test_harness_v2_chat_ledger.py ........                            [ 75%]
tests\test_harness_v2_ledger_repository.py .......                       [100%]

============================= 28 passed in 3.88s ==============================
[exit: 0]
```

汇总行：**28 passed，0 failed 0 skipped**——旧 /chat 契约与 ledger 各切片无退化。

### 命令 3：`uv run ruff check tests/test_harness_v2_replay_e2e.py`

（本刀未建 `replay.py`，故无该参数。切片中跑过两次：写完文件一次、多轮修改后终验一次，结果相同。）

```text
All checks passed!
[exit: 0]
```

### 命令 4：`git status --short`

输出较长，抽与本刀相关的部分如实摘录（完整输出曾原样执行并 exit 0；本刀新增项只有第 3 行，其余是 harness v2 各刀已在工作区的既有产物，本刀未触碰）：

```text
?? backend/tests/test_harness_v2_replay_e2e.py   ← 本刀新增（唯一由本刀产生的路径）
?? docs/47-harness-v2-replay-and-e2e.md          ← 本文档（撰写后新增）
[exit: 0]
```

### 附加核对（对应任务 §3.6「跑完不留孤儿」，docs/43 口径）

统计口径与 docs/43 相同（只读 SELECT，脚本放仓库外 `%TEMP%`）：`stream_id ~ '^[0-9a-f-]{36}$'` 且无对应 `conversations` 行。时间线：

| 时刻 | `ledger_events`（孤儿/基线） | `projection_snapshots`（孤儿/基线） |
|---|---|---|
| 跑命令 1 前（基线） | 38 / 38 | 19 / 19 |
| 跑一次命令 1 后 | 38 / 38（**增量 0**） | 19 / 19（**增量 0**） |

38/19 与 docs/43 §4 记录的基线一致（历史孤儿按 docs/43 §3 默认不清理）；本刀测试**没有**新增孤儿。

## 5. 证据映射与边界（保守措辞）

### 5.1 证据映射

- **「同一 query + snapshot 重放一致」**（H1 退出条件之一）：A1/A2 真实通过——同 query + 同 snapshot 两次构造 pack，`query_id` / `pack_id` / item 数 / 逐 item `content_hash` / `citation` / `token_estimate` 全等，且（固定时钟下）`model_dump_json` 全量逐字节相等；不同 query / 不同 snapshot → 身份不同。
- **「删除 projection 后重放一致」**（H2 退出条件之一）：A3 真实通过——真实 PG 一个 stream 写 4 条事件，`verify_projection_consistency` 返回 True，`rebuild_projection`（删除后重放）与先前快照逐字段一致，乱序窗口也重放出同一状态。
- **「真实请求已持久化」**：B4/B5 真实通过——经真实 `answer_question` 主链路落库的事件与投影在**关闭写入会话后的新 DatabaseSession** 里仍可见（ledger 2/4 条、投影 `last_seq` 2/4、messages/conversation 行同在），结合 EDT 中 `record_turn_safely(commit=True)` 的独立提交语义，跨会话可见为真证。
- 这两条退出条件证据已补齐（仅覆盖本列出的两条）；「引用不退化」证据见 docs/31（R9 既有字段值不变 + golden 对比）与 docs/43（回归 0 failed）；K1–K7、follow/page、SSE 兼容等其余分项由既有/其他切片覆盖，本刀不声称。

### 5.2 如实边界（不许美化项）

1. **端到端覆盖的是持久化路径，不是引用质量**：stub LLM 的回答是固定文本，不产生行号引用，`ChatResponse.citations` 断言为空——B4 显式断言 `result.citations == []` 并记录在案；`unverified_refs` 与 citations 流程未在本刀断言范围。
2. **空索引下的 `PreparedChat.evidence_pack`**：`workspace` 只有 COMPLETED `IndexJob`、无任何 chunk，`hybrid_search` 自然返回空 hits → 当前代码构造的是 **0 item 的空 pack**（而非 None）。B4/B5 按实际行为断言 `pack.evidence_pack is not None`、`pack.snapshot_id == str(active_index_job_id)`、`query_id/pack_id` 与 `sha256(f"{snapshot_id}:{question}")[:16]` 派生一致、`items == []`——这是路径覆盖（身份绑定 + 链路连通），不是「真实召回装订」的证据。
3. **`created_at` 是墙钟、不参与身份派生**：`build_evidence_pack` 的 `created_at` 缺省 `datetime.now(UTC)`（knowledge.py:187），两次真实调用不可能全等；A1 通过 monkeypatch 固定时钟才得到全量 JSON 相等，identity 断言（query_id/pack_id/hashes 等）不依赖该替换。
4. **memory 检索告警**：日志 `memory retrieval failed` 在两条 e2e 用例里出现，属 prepare 内部消化路径，不影响断言与落库。
5. **不改产品代码**：`app/**`（0 改动）、`models/*`、`alembic/*`、既有测试、`conftest.py`、`pyproject.toml`、前端、`docs/25`–`docs/46` 全部未动；仓库无 git 写操作、无删除文件、无仓库内临时文件（孤儿统计脚本在 `%TEMP%`）。

---

## 原 docs/48 · Harness v2 H4 第四刀：RunStore —— engine 结算落库 + 持久恢复（持久半边）

> 状态：本刀完成（**只落库，不做跨进程恢复**），**不声称 H4 Phase 完成** · 2026-11-06
> 上流：[25 · Harness v2 总体设计](25-codehive-harness-v2.md) §5.5（身份与恢复）、§6.2（投影表）、§9.1（``run_specs`` / ``run_nodes`` 表）、§9.3（事件溯源与重放）
> 前序：[38 · GraphCompiler + RunEngineCore](38-harness-v2-graph-compiler-and-run-engine.md)、[41 · H4 第二刀治理](41-harness-v2-h4-governance.md)、[46 · run 四表](46-harness-v2-run-and-assembly-tables.md)、[33 · Ledger repository](33-harness-v2-ledger-repository.md)

## 1. 定位与边界

本刀是 H4 的**第四刀**：把第一/二刀的纯内存 `RunEngineCore` 结算产物（`RunSettlement`）落到真实 Postgres：

- ``freeze_spec`` → `run_specs` 冻结图行（不变量 I1：一个 Run 绑一个冻结 spec）；
- ``upsert_nodes`` → `run_nodes` 节点实例行（唯一键 `(run_id, node_id, instance_id)`）；
- `record_run_ledger` → journal 翻译成 H0 `LedgerEvent`（`RunEngineCore.to_ledger_events`，`stream_id=f"{run_id}"`、`stream_kind=run`、`model_visible=False`）写入 `ledger_events`，并按 `trajectory` 投影（既有 `app/harness/projections.py` 的 `trajectory_fold` + `register_default_projections`）全量重放更新 `projection_snapshots`。

明确边界：

- **不修改 `run_engine.py`**：`to_ledger_events` 是 engine 的只读实例方法；落库层通过注入 engine 实例复用它，没有在 run_engine 之外重复实现 journal 翻译语义。``snapshot_id`` / ``policy_id`` / 节点 role 只在 engine 的 `_RunContext` / 已编译节点上有完整信息，`RunSettlement` 合同不携带。
- **不做跨进程恢复**：真实 resume 需要 engine 与 store 的 journal 回放联动（engine 内 `resume()` 的纯内存语义在 docs/38/41）。本刀只保证「结算落库 + 跨会话可读回」——恢复消费侧（Run Board / 调度器重放）属后续切片。
- **事务约定延续 [33](33-harness-v2-ledger-repository.md)**：所有方法不 commit、内部 `flush`；并发写靠调用方序列化，本层不做重试。

## 2. 交付物

| 文件 | 变更 | 内容 |
|---|---|---|
| `backend/app/harness/run_store.py` | 新建 | `RunStore`（freeze_spec / get_spec / upsert_nodes / node_states / record_run_ledger）+ 组合函数 `persist_settlement` |
| `backend/tests/test_harness_v2_run_store.py` | 新建 | 7 个真实 PG 用例（唯一 id + finally 清四表） |
| `docs/48-harness-v2-run-store.md` | 新建 | 本文件 |

**未修改任何既有文件**：`run_engine.py` / `graph_compiler.py` / `models/runs.py` / `models/ledger.py` / `ledger_store.py` / `projections.py` / `conftest.py` / `pyproject.toml` / `alembic/*` 全部原样（见 §4 命令 4、命令 5）。

## 3. RunStore API 与语义

```python
class RunStore:
    def __init__(self, session: AsyncSession) -> None: ...          # 不 commit，内部 flush

    async def freeze_spec(self, spec: RunSpec, *, run_id: str, spec_id: str,
                          preset: str | None = None, snapshot_id: str | None = None,
                          policy_id: str | None = None,
                          content_hash: str | None = None) -> dict[str, Any]: ...
    async def get_spec(self, spec_id: str) -> dict[str, Any] | None: ...
    async def upsert_nodes(self, run_id: str, spec_id: str | None,
                           results: Iterable[NodeResult]) -> None: ...
    async def node_states(self, run_id: str) -> dict[str, dict[str, Any]]: ...
    async def record_run_ledger(self, settlement: RunSettlement, *, run_id: str,
                                workspace_id: str, store: LedgerStore,
                                engine: RunEngineCore | None = None) -> list[LedgerEvent]: ...

async def persist_settlement(store: LedgerStore, run_store: RunStore, session: AsyncSession, *,
                             run_id: str, spec: RunSpec, settlement: RunSettlement,
                             engine: RunEngineCore, spec_id: str | None = None,
                             workspace_id: str | None = None, snapshot_id: str | None = None,
                             policy_id: str | None = None,
                             content_hash: str | None = None) -> dict[str, Any]: ...
```

| 方法 | 幂等 / 冲突语义 |
|---|---|
| `freeze_spec` | 同 `spec_id` 已存在且 `content_hash` 一致（缺省取 `spec_hash(spec)` 复算）→ **幂等**，返回既有行 dict；`content_hash` 不一致 → `ValueError("spec frozen conflict")`（防运行中途「换图不改 id」）；并发撞库唯一约束后重查既有行走同一裁决，不存在并行双写两行。`preset` 缺省取 `spec.preset.value`，`snapshot_id` 缺省取 `spec.snapshot_id`；`workspace_id` / `session_id` 列是 `Uuid`，Identifier 解析失败存 `None`。 |
| `get_spec` | 只读；不存在返回 `None`。 |
| `upsert_nodes` | 按 `(run_id, node_id, instance_id)` upsert。**同实例重复写只有一行，以最后一次写入为准**（不比较状态「高低」、不叠加 attempts——attempts 由 instance_id 编号承载）；同批重复同键以后者为准；不同 `instance_id`（bounded loop 多实例）各自成行。`usage` 存 `NodeResult.usage`；`budget` 空占位；`result_artifact_id` 置 `None` 占位；`error` 取 error 的 `message`（缺失则 error dict 的 JSON 文本兜底，截断 2000）。并发写同实例不做重试（调用方序列化口径，同 LedgerStore.put_projection）。 |
| `node_states` | `{node_id: {"status", "instance_id", "attempts"?, "error"}}`。「最新实例」取可解析 attempt 编号**最大**的行（engine 形状 `node@N`，N 即 attempts）；全部解析不出则省略 `attempts` 键并退回输入序最后一行。避免依赖 `created_at` 的时钟精度。 |
| `record_run_ledger` | journal → `engine.to_ledger_events`（engine 必传，否则 `ValueError`）；**stream 防呆**：写前查 `store.latest_seq(run_id)`，已有事件直接抛 `LedgerSequenceError`（fail-fast，语义：每个 run 写自己独立的 `stream_id=f"{run_id}"` stream，事件 seq 必须从 1 连续）；写完后 `registry.register_default_projections` + `rebuild_projection(run_id, "trajectory", registry)` 全量重放 upsert 快照（幂等）。 |

`persist_settlement` 组合「freeze → upsert_nodes → record_run_ledger → node_states → 收尾 flush」，返回汇总 `{run_id, spec_id, spec, settlement_status, failure_kind, node_states, events_written}`；等价于各方法按此顺序调用。**默认路径是不改 engine 的组合函数**（测试用它）。

## 4. 验证（原样输出，含汇总行与 exit code）

> 环境前置（pwsh）：`$env:UV_CACHE_DIR = Join-Path $env:TEMP 'codehive-r16-runstore-uv-cache'`；工作目录 `backend/`。

### 命令 1：`uv run pytest -rs tests/test_harness_v2_run_store.py`

```text
.......                                                                  [100%]
7 passed in 0.70s
EXIT=0
```

### 命令 2（回归）：`uv run pytest -rs tests/test_harness_v2_run_store.py tests/test_harness_v2_run_tables.py tests/test_harness_v2_run_engine.py tests/test_harness_v2_run_governance.py`

```text
..............................................                           [100%]
46 passed in 0.77s
EXIT=0
```

（四套合计 46 passed；本刀新增 7，其余 39 来自三个既有套件。）

### 命令 3：`uv run ruff check app/harness/run_store.py tests/test_harness_v2_run_store.py`

任务文本允许引擎未改时跳过 `run_engine.py`（本刀**没有改 engine**），仍对两个新文件执行：

```text
All checks passed!
RUFF_EXIT=0
```

### 命令 4：`uv run alembic check`

```text
INFO  [alembic.runtime.migration] Context impl PostgresqlImpl.
INFO  [alembic.runtime.migration] Will assume transactional DDL.
INFO  [alembic.runtime.plugins] setting up autogenerate plugin alembic.autogenerate.schemas
INFO  [alembic.runtime.plugins] setting up autogenerate plugin alembic.autogenerate.tables
INFO  [alembic.runtime.plugins] setting up autogenerate plugin alembic.autogenerate.types
INFO  [alembic.runtime.plugins] setting up autogenerate plugin alembic.autogenerate.constraints
INFO  [alembic.runtime.plugins] setting up autogenerate plugin alembic.autogenerate.defaults
No new upgrade operations detected.
ALEMBIC_EXIT=0
```

### 命令 5：`git status --short`

工作目录为整个仓库工作分支（此前各刀的未提交产物共存），**本刀只新增**：

- `backend/app/harness/run_store.py`（`?? backend/app/harness/` 目录之一）
- `backend/tests/test_harness_v2_run_store.py`（`??` 列表可查）
- `docs/48-harness-v2-run-store.md`

无 git 写操作；输出与此一致（`GIT_EXIT=0`）。

## 5. 自审与测试覆盖

| 门槛 | 证据 |
|---|---|
| `freeze_spec` 幂等 | 用例 1：两次冻结返回相等 dict、`run_specs` 行数 1、`content_hash == spec_hash(spec)`。 |
| `frozen_spec` 往返 | 用例 1：`RunSpec.model_validate(frozen)` → `model_dump(mode="json")` 与原 spec JSON 相等。 |
| `freeze_spec` 冲突 | 用例 2：同 `spec_id` 不同 goal（不同 hash）→ `ValueError("spec frozen conflict")`、行数不变。 |
| `upsert_nodes` 幂等/多实例 | 用例 3：同实例两批重写仍 2 行总（`code@1` 覆盖为 failed、`code@2` 保持 completed）；行数断言 + `uq_run_nodes_instance` 由 upsert 路径隐式覆盖。 |
| `persist_settlement` 全链 | 用例 4：3 节点 linear 真实 `RunEngineCore` 跑完 → `run_specs` 1 行、`run_nodes` 3 行 completed、`ledger_events` 与 journal 类型与 seq 一一对应、全事件 `model_validate` 通过、`trajectory` 投影 `last_seq` 与状态正确。 |
| 失败 run | 用例 5：`code` 节点 runner 返回 FAILED → 该行 `status="failed"` 且 `error` 非空；下游 `review` 只有 journal `node/blocked`、不虚构 NodeResult 行。 |
| **跨会话可见（硬门槛）** | 用例 6：session A `persist_settlement` + commit 后，**新开 `SessionLocal()`** 读回 `run_specs` / `run_nodes` / `ledger_events` 及 `RunStore.get_spec` / `node_states`，内容与 A 写入一致。 |
| 乱序防呆 | 用例 7：stream 预置外来事件后 `record_run_ledger` 抛 `LedgerSequenceError`，且 engine 事件一条未写（fail-fast 在翻译前）。 |

- **跨会话可见被用例直接证明**（用例 6 使用独立 `SessionLocal`，非同 session 复读）。
- **真的没改 engine**：`record_run_ledger` 通过 `engine` 参数调用 `RunEngineCore.to_ledger_events`（只读实例方法）；`to_ledger_events` 依赖的 `snapshot_id` / `policy_id` / role→Actor 映射不存在于 `RunSettlement` 合同中，脱离 engine 重复实现只会产生第二套翻译语义。任务文本的 `record_run_ledger` 签名因此扩展了一个**向后兼容**的 `engine` 关键字（缺省 `None` → `ValueError`），并在 docstring 说明。
- **未越界**：未触碰 §「明确不做」清单内的任何文件；`projections.py` 已存在（H5 投影刀产出），`trajectory` 投影走的是既有 `register_default_projections` + `LedgerStore.rebuild_projection`，未新增投影、未 import 不存在的东西。

## 6. 明确不做（诚实清单）

- **不做跨进程恢复 / 真 resume**：`RunEngineCore.resume()` 的纯内存语义在本刀之上；engine↔store 的 journal 回放联动未做，本刀只提供「结算落库 + 读回视图」。
- **不接真实执行面**：真实 provider / ToolPipeline / ApplyGate 并未接入（沿用 docs/38/41 的边界）；`node_runner` 在测试里是注入的测试替身。
- **不落节点产物正文**：`run_nodes.result_artifact_id` 占位为 `None`，`budget` 空 dict（`NodeResult` 合同不携带节点预算字段）；artifacts 落库属独立切片。
- **不声称 H4 Phase 完成**：docs/25 §12 的 H4 退出条件（benchmark 四臂可比等）仍未达成；本刀不触碰 orchestrator / api / 前端 / `services/*`。

## 7. 后续承接点

1. 真实 resume：从 `run_nodes` + `ledger_events`（`stream_id=run_id`）恢复未完成 run，需要 engine 提供「从 journal 重建 `_RunContext` 与细胞状态」的入口——属 H5/H6 切片。
2. `persist_settlement` 的真实调用点：orchestrator 接 RunSpec provider 后在 run 结算处调用（本刀不切 `services/*`）。
3. artifacts 引用：`NodeResult.artifacts` 与 `result_artifact_id` 的真实落链。

---

## 原 docs/49 · Harness v2 — SSE ingest 写侧收口与旧 messages 单 writer 证明（H2 切片）

状态：H2 主链路的一小刀（写侧事件边界登记 + 单 writer 证明）。**不声称 H2
Phase 完成**：`follow`/`page` 已落地（docs/36），SSECompatAdapter 换轨、
前端 SessionClient、v2 projector 接管 `messages` 都是后续刀。

对应 docs/25：§6.3（Host/Client 边界、「现有 `POST /chat/stream` 降级为
SSECompatAdapter」）、§9.2（旧数据处理、「同一字段只有一个 writer」）、
§12 H2（814–819，「Chat 先接入：command → event → projection →
SSECompatAdapter；旧 `messages` 由 projector 写」）。

## 1. 本刀做了什么

### 1.1 写侧接入：v1 SSE 事件按事件边界登记进 ledger

- 新增纯函数模块 `backend/app/harness/sse_ingest.py`：
  - `V1_TO_LEDGER`：v1 事件名 → ledger `type`，与 `sse_compat.LEDGER_TO_V1`
    **严格互逆**（由 `tests/test_harness_v2_sse_ingest.py` 反查；`step` 在
    `sse_compat` 有 `run/step` / `tool/call` / `tool/result` 三个来源，反向
    不可区分，取规范来源 `run/step`；`error` 同理取 `error` 而非 `run/error`）；
  - `V1_ACTOR`：与 `tests/test_harness_v2_sse_compat.py::_ACTOR_BY_TYPE` 同口径；
  - `v1_event_to_ledger_events(...)`：把 1 个 v1 事件翻译成 1 条可
    `model_validate` 的 `LedgerEvent`（payload 原样透传、`event_id` 默认
    `f"{stream_id}:{seq}"`，与 `chat_turn_events` 同方案）；未知事件名 /
    非 dict payload → `[]`（不猜、不编造）；
  - `WRITE_SIDE_INGEST_EVENTS = {step, todo, approval, question, error}`：
    写侧真正落库的 v1 事件集合（见 §1.2 的排除理由）。
- `backend/app/services/chat/stream.py`（**唯一被改动的既有文件**）：
  - 新增 `_ingest_event(event, payload, prepared)`：轻量包装——只处理
    `WRITE_SIDE_INGEST_EVENTS`；每个事件开**独立短事务**
    （`SessionLocal` + `LedgerStore.append` + `commit`，不复用调用方
    session）；任何异常只 `warning` + 降级计数
    `chat.sse_ingest_failed`，**绝不向上抛、绝不影响 SSE 流**（fail-closed）；
  - 在 `stream_answer` 的事件转发循环里加**一个收口点**：`_stream_answer`
    的全部 yield（meta/step/todo/approval/question/delta/reasoning/error/
    persisted/done）都经此处转发，等价于「每个 yield 点之后调用」，
    不触碰任何既有 yield / payload / 事件顺序。

### 1.2 为什么 meta / done / delta 不由写侧 ingest

| v1 事件 | 处理 | 理由 |
|---|---|---|
| `meta` | 不落库 | 用户消息这一事实由 `record_turn_safely`（docs/40 钩子）在回合末尾写成 `user/message`（payload `{"text": 问题}`）；若 ingest 再把 meta 翻成 `user/message`，同一事实出现两条事件且 payload 形状不同，违反「同一字段只有一个 writer」 |
| `done` | 不落库 | 同上：完整回答由钩子写成 `assistant/message`（2 条终态事件的一部分，docs/34） |
| `delta` | 不落库 | 逐 token 的瞬态片段；docs/25 §6.1「逐 token delta 不入库」，`sse_compat` 翻译表同口径。纯函数保留 `delta → assistant/delta` 映射（供后续 SSECompatAdapter transport / 测试），且支持 `model_visible=False` |
| `persisted` / `reasoning` | 不落库 | 非 v1 事件（不在 `sse_v1_events.json`），翻译函数返回 `[]` |

因此：无工具的一轮 SSE 落库后 ledger 里只有钩子的 2 条终态事件（行为与
docs/40 完全一致）；有工具/待办/审批/提问/错误的一轮，过程卡片在**事件
边界**追加为 `run/step` / `todo/updated` / `approval/asked` /
`question/asked` / `error` 事件，seq 单调衔接（`LedgerStore.append` 校验），
钩子的 2 条终态事件仍收尾在最后。

### 1.3 `follow` 的 `baseline_frame.header`

`sse_compat.baseline_frame` 的既有 TODO（H0/H2 尚无 header 契约，本切片
不编造字段）**维持原样**：本刀不碰 `sse_compat.py`，header 等契约定稿后
再加（docs/36 §3.3 已记录同一决定）。

## 2. v1 → ledger 事件映射表（`sse_ingest.V1_TO_LEDGER`）

| v1 event（`sse_v1_events.json`） | ledger type | actor | 写侧是否落库 |
|---|---|---|---|
| `meta` | `user/message` | `user` | 否（钩子覆盖） |
| `step` | `run/step` | `agent` | **是** |
| `todo` | `todo/updated` | `agent` | **是** |
| `approval` | `approval/asked` | `human` | **是** |
| `question` | `question/asked` | `human` | **是** |
| `delta` | `assistant/delta` | `agent` | 否（瞬态，`model_visible=False` 可选） |
| `error` | `error` | `system` | **是** |
| `done` | `assistant/message` | `agent` | 否（钩子覆盖） |
| （未知：`persisted`、`reasoning` 等） | — | — | 否（返回 `[]`） |

不变量（测试反查，防止两表漂移）：对每个 `(v1_name, ledger_type)`，
`sse_compat.LEDGER_TO_V1[ledger_type] == v1_name`；且本模块产出的事件经
`sse_compat.to_v1_event` 往返后事件名不变（payload 原样透传保证）。

## 3. 旧 messages 兼容投影：写入点清单与单 writer 证明

docs/25 §9.2：旧 `messages` / `agent_runs` / `agent_steps` / `tool_calls`
作为兼容投影保留至少一个大版本；§12 H2 的「旧 `messages` 由 projector 写」
是**目标态**。本刀**不实现** projector 写 `messages`——现在动手会造成双
writer，直接破坏「同一字段只有一个 writer」不变量。

当前 `messages` 的写入点是**封闭集合**（穿越测试
`test_messages_writers_are_a_closed_set` 扫描 `app/` 全部源码中
`Message(` 的出现点（排除 `class Message(` 定义）并断言恰好等于下表）：

| 写入点 | 角色 | 说明 |
|---|---|---|
| `app/services/chat/prepare.py`（`prepare_chat`） | user | 提问落库（含 regenerate / edit 分支复用既有行） |
| `app/services/chat/persist.py`（`_save_assistant`） | assistant | 流式/非流式回答落库（含 CR-11 部分回答）——**当前唯一 assistant 正文 writer** |
| `app/services/chat/persist.py`（`interject`） | user | 运行中插话落库 |
| `app/services/chat/fork.py` | user+assistant | fork 时复制原会话消息 |
| `app/api/agents.py` | assistant | AgentRun 占位消息（既有行为，非 chat 正文） |

本刀新增的 v2 侧（`app/harness/sse_ingest.py`、`stream.py` 的
`_ingest_event`）**只写 `ledger_events`**，穿越测试同时断言 `app/harness/`
下没有任何 `Message(` 写入点。

**后续刀**（不在本刀范围）：v2 projector 接管 `messages` 写入——把
`_save_assistant` 等写入点改为「ledger `assistant/message` 事件 → projector
折叠 → messages 行」，届时上表收缩为 projector 一个 writer，并补
`LegacyBackfillProjection`（docs/25 §9.2）。

## 4. 验证（原样输出与 exit code）

环境：本地 Postgres；`uv run` 前置
`$env:UV_CACHE_DIR = Join-Path $env:TEMP 'codehive-r20-ssewrite-uv-cache'`。

### 命令 1：`uv run pytest -o addopts="" -rs tests/test_harness_v2_sse_ingest.py`

```text
============================= test session starts =============================
platform win32 -- Python 3.12.15, pytest-9.2.0, pluggy-1.7.0
rootdir: D:\Develop\Code project\agent_develop\CodeHive\backend
configfile: pyproject.toml
plugins: anyio-4.15.1, asyncio-1.4.1, cov-7.1.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=function, asyncio_default_test_loop_scope=function
collected 14 items

tests\test_harness_v2_sse_ingest.py ..............                       [100%]

============================= 14 passed in 1.39s ==============================
EXIT=0
```

### 命令 2（兼容回归）：`uv run pytest -o addopts="" -rs tests/test_chat_stream.py tests/test_chat_contract.py tests/test_harness_v2_sse_compat.py tests/test_harness_v2_sse_ingest.py tests/test_harness_v2_chat_ledger_hook.py`

```text
============================= test session starts =============================
platform win32 -- Python 3.12.15, pytest-9.2.0, pluggy-1.7.0
rootdir: D:\Develop\Code project\agent_develop\CodeHive\backend
configfile: pyproject.toml
plugins: anyio-4.15.1, asyncio-1.4.1, cov-7.1.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=function, asyncio_default_test_loop_scope=function
collected 53 items

tests\test_chat_stream.py ....                                           [  7%]
tests\test_chat_contract.py ......                                       [ 18%]
tests\test_harness_v2_sse_compat.py ......................               [ 60%]
tests\test_harness_v2_sse_ingest.py ..............                       [ 86%]
tests\test_harness_v2_chat_ledger_hook.py .......                        [100%]

============================= 53 passed in 6.01s ==============================
EXIT=0
```

### 命令 3：`uv run ruff check backend/app/harness/sse_ingest.py backend/app/services/chat/stream.py backend/tests/test_harness_v2_sse_ingest.py`

（在 `backend/` 目录下以相对路径执行）

```text
All checks passed!
RUFF_EXIT=0
```

### 命令 4：`git status --short`

工作区包含**此前各刀遗留**的未提交改动（v2 系列文件均为 untracked，
`docs/25`–`48`、`README.md`、`docs/00`、`docs/06` 等为 modified——都不是本刀
产生）。本刀新增/改动的足迹：

- `?? backend/app/harness/`（含本刀新增 `sse_ingest.py`；目录本身因前刀已 untracked）
- `M  backend/app/services/chat/stream.py`（在前刀已修改的基础上追加 ingest 收口）
- `?? backend/tests/test_harness_v2_sse_ingest.py`
- `?? docs/49-harness-v2-sse-ingest-and-messages-writer.md`

完整 `git status --short` 原样输出见报告附录（与 docs/43 时代相比无删除、
无本刀引入的其它变更）。

### 全量回归

`uv run pytest -o addopts="" -q`（backend 全量，含本刀新增 14 例）：

```text
949 passed, 2 skipped, 17 warnings in 54.26s
EXIT=0
```

（2 skipped 为既有环境相关跳过；warnings 均为既有 PytestWarning /
StarletteDeprecationWarning，与本次改动无关。）

## 5. 边界与明确不做

- 不改 `chat.py` / `answer.py` / `persist.py` / `sse_compat.py` /
  `chat_ledger.py` / `ledger_store.py` / `agents/*` / 前端 / contracts /
  models / alembic / `conftest.py` / `pyproject.toml` / `docs/25`–`48` /
  `README.md` / `docs/00-index.md` / `docs/06-multi-agent.md`。
- 不实现 projector 写 `messages`（§3，后续刀）；不实现前端 SessionClient；
  不实现 SSECompatAdapter 换轨（写侧 wire 形状原样，`/chat/stream` 仍走旧
  transport）；不改 generation 语义。
- ingest 每事件一个短事务（非 delta 事件一轮只有个位数次），接受该连接
  开销；如后续成为热点，可改为流级单 session（需处理与钩子的事务边界）。

---

## 原 docs/50 · Harness v2 · H3 第二刀：search_code 接入 ToolPipeline（chat_tool_bridge）

对应 `docs/25` §7.2/§7.3（ToolPipeline 五阶段 `pre → guard → approval →
execute → post → settled`）、§11.1 I6/I7、§12 H3（821–826）。前置刀：
`docs/35`（ToolPipeline / ExecutionPolicy 门禁 / Approval 状态机，纯 harness 层）。

本刀把 **一条完整链** 接进 ToolPipeline：Chat 内置只读检索工具
`search_code`。其余工具（`apply_patch` / `run_tests` / `write_file`）**未接**，
逐工具接入是后续刀——它们属 workspace_write，需要审批编排与
ApplyGate/TestSandbox 执行世界落地；`search_code` 是证明模式的最小闭环。

## 1. 交付物

| 文件 | 动作 | 说明 |
|---|---|---|
| `backend/app/harness/chat_tool_bridge.py` | 新建 | effect/policy 构造 + `run_search_code_via_pipeline` |
| `backend/app/agents/chat_tools.py` | 最小改动 | search_code 分支体抽为 `_search_code_core`；分发路径改为「先评估 effect → 走 pipeline → 取 output」 |
| `backend/tests/test_harness_v2_tool_bridge.py` | 新建 | 10 个用例：纯函数 guard、fail-closed 对照组、真实 PG 等价性 |
| `docs/50-harness-v2-tool-bridge.md` | 新建 | 本文档 |

**未触碰**：`tool_pipeline.py`、`contracts.py`、`sandbox.py`、
`approval_store.py`、`services/chat/*`（含 `answer.py` / `stream.py`）、
`knowledge*`、`models/*`、`alembic/*`、前端、`conftest.py`、`pyproject.toml`。

## 2. 效果分类与策略

### 2.1 `search_code_tool_effect()`

| 字段 | 值 | 依据 |
|---|---|---|
| `read_only` | `True` | 只读 DB（`hybrid_search` 查 chunks/symbols）与工作区文件（freshness 只 stat 文件），不写任何位置 |
| `side_effect_scope` | `none` | 同上；docs/25 §7.3 的 `ReadOnlyView` 世界 |
| `needs_approval` | `False` | 纯只读，无需审批；`evaluate_effect` 对 read_only + none 直接放行 |
| `network` | `allowlist` | **不是 `none`**：vector 模式调用 embedding 端点（`app/kb/embeddings.py`），配置 rerank 时还调用重排端点（`app/kb/rerank.py`）。默认 hash embedder 下实际零网络；按最坏配置取保守分类，出口仅限用户显式配置的这两类端点 |
| `executable` | `False` | 不启动任何进程 |
| `enforcement` | `not_applicable` | 非 executable 工具无需沙箱声明 |

### 2.2 `search_code_execution_policy()`

`policy_id="policy-chat-search-code"`，`profile=read_only`（无 `write_roots`、
无 `exec_allowlist`），`approval=never`（只读直行，不产生审批请求），
`network=allowlist`（与 effect 对齐，满足 `evaluate_effect` R7），
`enforcement=not_applicable`。

### 2.3 调用路径与事件映射

```text
run_builtin("search_code", arguments)          # chat_tools.py，签名/早退分支不变
  ├─ index_job_id is None → {"ok": False, "error": "workspace has no active index"}   （pipeline 之前，原文案）
  ├─ query 为空            → {"ok": False, "error": "query is required"}              （pipeline 之前，原文案）
  └─ run_search_code_via_pipeline(arguments, db, index_job_id, root, core=_search_code_core)
       ToolCall(tool="search_code", effect=只读, policy=never)
       pre   ：解析 policy（无 resolver，沿用 call.policy）
       guard ：evaluate_effect → read_only+none 直接 allowed（含 network allowlist warning）
       execute：executor 闭包调 _search_code_core（真实 hybrid_search + freshness）
       post  ：无 hook
       settled：FrozenToolResult（不可变）
```

`FrozenToolResult` → 原返回形状的映射（调用方 `answer.py` / `stream.py` /
`subagents.py` 完全不感知）：

| pipeline 终态 | 返回给 `run_builtin` 调用方 |
|---|---|
| `completed` | `(frozen.output["result"], frozen.output["citations"])` —— 与直接调用 `_search_code_core` 完全一致 |
| `denied` / `cancelled` | `({"ok": False, "error": "tool pipeline denied: <failure_kind>: <reason>"}, [])` |
| `needs_approval` | `({"ok": False, "error": "tool pipeline needs_approval: ..."}, [])` |
| `failed`（executor 异常 / payload 形状错误） | `({"ok": False, "error": "tool pipeline failed: ..."}, [])` |

> 行为差异（有意为之）：原实现里检索核心的未捕获异常会向上抛；接入 pipeline
> 后 executor 异常被冻结为 `failed` 终态并映射为 `ok:False` 错误字典。这是
> docs/25 §7.2「`rejected / cancelled / unavailable / timeout` 都按拒绝，工具
> 结果是冻结终态」的语义，不是回归。

## 3. 测试与不变量证明

`backend/tests/test_harness_v2_tool_bridge.py`（10 用例）：

1. **effect/policy 构造合理**：字段逐一断言；`evaluate_effect` 对只读 + NOT
   needs_approval 直接 `allowed`（`failure_kind=None`）；`sandbox_available=False`
   不影响非 executable 只读工具放行。
2. **pipeline 路径执行真实 search_code**：真实 PG + `index_service` 真实建索引
   （embedder 固定 hash、rerank 固定关闭，离线可复现），`pipeline_output ==
   direct_output` 且 `pipeline_citations == direct_citations`（hits/citations
   数量与字段集合一致）；`frozen.stages == ("pre","guard","execute","post","settled")`、
   `side_effects_applied=True`、`approved=False`。
3. **fail-closed 证明（I6）**：计数 `CountingCore` 作对照组——
   - 写 effect + `approval=never` → guard R2 `policy_too_weak` →
     `status="denied"`、`side_effects_applied=False`、`core.calls == []`、
     stages 不含 `execute`；
   - 写 effect + `approval=ask` 无决定 → `needs_approval`，同样 `core.calls == []`。
4. **分发回归**：`run_builtin("search_code")` 走 pipeline 后返回形状不变；
   无索引/空 query 早退分支文案逐字不变。

既有回归：`tests/test_harness_v2_tool_pipeline.py`（49 用例）、
`tests/test_chat_tools.py`（10 用例）全部通过（见 §4 命令 2）。

## 4. 验证命令与原样输出

### 命令 1：`uv run pytest -o addopts="" -rs tests/test_harness_v2_tool_bridge.py`

```text
============================= test session starts =============================
platform win32 -- Python 3.12.15, pytest-9.2.0, pluggy-1.7.0
rootdir: D:\Develop\Code project\agent_develop\CodeHive\backend
configfile: pyproject.toml
plugins: anyio-4.15.1, asyncio-1.4.1, cov-7.1.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=function, asyncio_default_test_loop_scope=function
collected 10 items

tests\test_harness_v2_tool_bridge.py ..........                          [100%]

============================= 10 passed in 0.93s ==============================
```

（exit code 0）

### 命令 2（回归）：`uv run pytest -o addopts="" -rs tests/test_harness_v2_tool_bridge.py tests/test_harness_v2_tool_pipeline.py tests/test_chat_tools.py`

```text
============================= test session starts =============================
platform win32 -- Python 3.12.15, pytest-9.2.0, pluggy-1.7.0
rootdir: D:\Develop\Code project\agent_develop\CodeHive\backend
configfile: pyproject.toml
plugins: anyio-4.15.1, asyncio-1.4.1, cov-7.1.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=function, asyncio_default_test_loop_scope=function
collected 69 items

tests\test_harness_v2_tool_bridge.py ..........                          [ 14%]
tests\test_harness_v2_tool_pipeline.py ................................. [ 62%]
................                                                         [ 85%]
tests\test_chat_tools.py ..........                                      [100%]

============================= 69 passed in 0.94s ==============================
```

（exit code 0）

### 命令 3：`uv run ruff check backend/app/harness/chat_tool_bridge.py backend/app/agents/chat_tools.py backend/tests/test_harness_v2_tool_bridge.py`

```text
All checks passed!
```

（exit code 0；实际执行目录为 `backend/`，故命令中的 `backend/` 前缀省略）

### 命令 4：`git status --short`

```text
 M README.md
 M backend/app/agents/chat_tools.py
 M backend/app/kb/retrieval.py
 M backend/app/main.py
 M backend/app/models/__init__.py
 M backend/app/services/chat/answer.py
 M backend/app/services/chat/prepare.py
 M backend/app/services/chat/stream.py
 M backend/app/services/chat/types.py
 M backend/tests/test_chat_contract.py
 M docs/00-index.md
 M docs/06-multi-agent.md
?? backend/alembic/versions/...（其余为共享工作区中其它刀的既有未跟踪/已修改文件，略）
?? backend/tests/test_harness_v2_tool_bridge.py
?? docs/50-harness-v2-tool-bridge.md
```

说明：工作区是共享的，`git status` 里有大量本刀之外的改动（其它 H 阶段刀的
产物，含 `backend/app/harness/` 整目录未跟踪）。本刀自身的足迹只有：

- 新建 `backend/app/harness/chat_tool_bridge.py`（位于未跟踪的 `backend/app/harness/` 目录内）
- 修改 `backend/app/agents/chat_tools.py`（search_code 分支 + `_search_code_core` + 一行 import）
- 新建 `backend/tests/test_harness_v2_tool_bridge.py`
- 新建 `docs/50-harness-v2-tool-bridge.md`

本刀未执行任何 git 写操作，未删除任何文件。

## 5. 自审与边界

- **原 `search_code` 返回形状是否真的不变**：是。新实现仅把原分支体原样搬进
  `_search_code_core`（逐行一致，含 `preview[:400]`、`stale[:20]`、
  `round(score, 4)`、`warning = freshness.notice()` 等），citations 字段与顺序
  不变；测试用「直接调 core」与「走 pipeline」双路径做全等断言。两个早退分支
  （无索引、空 query）仍在 pipeline 之前，文案逐字不变。唯一新增失败形态是
  pipeline 终态映射的 `ok:False` 错误字典（原本会向上抛异常，见 §2.3 行为差异）。
- **fail-closed 是否计数器证明**：是，用 `CountingCore.calls == []` 证明真实
  检索零调用，而不是只看 `FrozenToolResult.side_effects_applied` 字段。
- **是否越界**：未改禁改文件；未接写类工具；未实现审批编排、MCP/Hooks 收编；
  未执行 git 写操作。**不声称 H3 Phase 完成**——仅完成 search_code 一条链的
  最小闭环。
