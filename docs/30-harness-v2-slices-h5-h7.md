# 30 · Harness v2 切片合订（五）· H5–H7

> 状态：**合订归档** · 2026-11-06 · 只做合并，不改正文
> 覆盖：本文档由原 `docs/59`–`docs/66` 共 8 份逐刀切片文档合并而成。
> **本文档由原 docs/59–docs/66 合并**（原文件已归档删除，正文与验证证据逐字保留在本文件各小节内）。
> 原编号定位：原文中的 `docs/NN` 交叉引用（如「见 docs/30 §8」）**保持原样、未按新编号改写**；请先用下方映射表把原编号定位到本文档的对应小节，再在该小节内按原 `§N` 找段落。
> 合集主题：follow opening frame 的 header / generation、ImpactGraph、run 状态投影、messages 兼容投影与 writer 切换、SessionClient、TrajectoryPanel e2e、node provider 骨架

## 合订说明与原文映射

- 「本文件小节」列按本文 `## 原 docs/…` 小节的出现顺序编号（§1 = 首个小节），与原文编号升序一一对应。
- 原文正文中以 `# ` 开头的行均位于代码围栏内，属 shell / Python 注释，不是文档标题。
- 原文指向旧文件名的相对链接（如 `26-harness-v2-h0-contract-freeze.md`）随原文件删除而失效；请用下表定位，不要按链接跳转。
- 原文的「状态」「明确未完成 / 已知限制」等自我限定表述一律保留，不因合订而上调。

| 原编号 | 本文件小节 | 原标题 |
|---|---|---|
| `docs/59` | §1 | Harness v2：follow opening frame 的 `header` 与 generation 语义 |
| `docs/60` | §2 | Harness v2 · H1 ImpactGraph 切片（变更影响有界遍历 → EvidencePack.graph_paths） |
| `docs/61` | §3 | Harness v2 H5 第四刀：RunDetailPage 的 run 状态轮询改为优先消费 trajectory projection（保留 fallback） |
| `docs/62` | §4 | Harness v2 · messages 兼容投影（projector 机制 + 与既有 writer 等价验证） |
| `docs/63` | §5 | Harness v2 H5 第五刀：Playwright e2e — TrajectoryPanel 断线/空态/终态渲染 |
| `docs/64` | §6 | Harness v2 · Browser SessionClient（eventWindow + cursor + generation + projectionBaseline） |
| `docs/65` | §7 | Harness v2 · messages writer 正式切换（§9.3 feature flag 共存，默认关闭） |
| `docs/66` | §8 | Harness v2 H4 收口：node_runner 真实 provider 适配层（占位骨架） |

---

## 原 docs/59 · Harness v2：follow opening frame 的 `header` 与 generation 语义

> 上游：[25 · Harness v2 总体设计](25-codehive-harness-v2.md) §6.3（Host/Client 边界：`follow` opening frame 带 `generation` / `header` / `tail_page` / `cursor` / `projection_baseline`；新 generation 原子替换窗口）、§9.3（版本与兼容性）；[36 · follow/page 与 SSE 兼容](36-harness-v2-follow-page-and-sse-compat.md)（本切片的前序实现：当时 `header` 未实现、generation 恒 1，本文收口）。
>
> 状态：H2 收口切片（**不声称 H2 Phase 完成**）。只读；不改任何业务写入路径。

## 0. 一句话结论

`follow` 的 opening frame 现在如实携带 `header`（流的头部元信息，全部由后端实际查询得到），`generation` 不再恒为 `1` 而是取 `LedgerStore.generation(stream_id)`（该 stream 有 `chat` 投影行则用其 `schema_version`，否则 `1`），`page` 响应新增 `gap` 标志用于 gap repair。服务端只输出事实（`generation` + `cursor` + `gap` + `header`），**不做**客户端整窗替换协议。

## 1. 目标与边界

- **`header`**：`baseline_frame` 的 opening frame 新增可选字段 `header`，内容为流头部元信息；数据由 `LedgerStore` 实际查询得到，**不编造**不存在的数据（模型/策略等尚无契约的字段一律不加）。stream 为空时 `header=None`。
- **generation 语义落地**：原先 `sse_compat.stream_generation()` 恒 `1`。本切片新增可注入来源 `LedgerStore.generation(stream_id)` 作为真实代次；`follow_stream` / `read_page` 改用它。`cursor` 仍为 `"<generation>:<seq>"`（既有格式不变）。generation 与客户端 cursor 前缀不一致时，**客户端**应整窗替换——本切片只保证服务端如实输出 `generation` + `cursor`。
- **gap repair**：`read_page` 已有；本切片确认 `follow` 发出的 `append` 帧带 `cursor`，并给 `page` 响应新增 `gap` 标志：当 `after_seq` 落后于现存最早事件时 `gap=true`。
- **不做**：不改 `ledger.py` / `chat_ledger.py` / `run_engine.py` / `run_store.py` / `models/*` / `alembic/*` / `services/*` / `agents/*` / 前端 / `conftest.py` / `pyproject.toml`；不做 WebSocket / LISTEN-NOTIFY；不实现客户端替换协议；不声称 H2 Phase 完成。

## 2. 语义定义

### 2.1 `header` 字段语义

`header` 由纯函数 `sse_compat.stream_header(...)` 构造，入参全部来自 `follow_stream` 的真实查询：

| 字段 | 类型 | 来源 | 空 stream |
|---|---|---|---|
| `stream_id` | `str` | 请求路径的 `stream_id` | 整体 `header=None` |
| `stream_kind` | `"session"` \| `"run"` \| `None` | 首事件（`order_by(seq).limit(1)`，实际用 `page(after_seq=0, limit=1)`）的 `stream_kind` | 整体 `header=None` |
| `workspace_id` | `str` \| `None` | 首事件的 `workspace_id` | 整体 `header=None` |
| `first_seq` | `int` | 首事件的 `seq` | 整体 `header=None` |
| `last_seq` | `int` | `LedgerStore.latest_seq(stream_id)`（当前 head seq） | 整体 `header=None` |
| `event_count` | `int` | `LedgerStore.event_count(stream_id)`（`SELECT count(*)`） | 整体 `header=None` |

- **空 stream 约定**：`stream_id` 不存在 / 无任何事件时 `header=None`（`stream_header` 返回 `None`）。docstring 已写明。
- **向后兼容**：`baseline_frame` 的 `header` 为**可选**关键字参数（默认哨兵）。调用方不传时输出仍是既有 5 键（`stream_id` / `generation` / `cursor` / `tail_page` / `projection_baseline`），不破坏既有纯函数调用；`follow_stream` 始终显式传入（空 stream 时传 `None`，于是 opening frame 带 `header=None`）。

### 2.2 generation 语义

`LedgerStore.generation(stream_id) -> int`（只读，不写任何行）：

| 条件 | generation | cursor 形态 |
|---|---|---|
| `projection_snapshots` 有该 stream 的 `chat` 行 | 该行 `schema_version` | `"<schema_version>:<seq>"` |
| 无该行（含空 stream / 未知 stream） | `1` | `"1:<seq>"` |

- **为什么用 `chat` 投影的 `schema_version` 当代次**：投影链路升级意味着事件窗口被重新物化，客户端本地 `eventWindow` 需要整窗替换。用「投影代次」而非「事件条数」是因为后者每次 append 都变，会把增量 append 变成每帧整窗替换（这正是否掉老实现的理由，见 docs/36 §3.3）。
- **客户端替换协议（仅文档，不在本刀实现）**：opening frame 的 `generation` 与客户端本地 cursor 前缀不一致时，客户端丢弃本地 `eventWindow` 并**用本 opening frame 原子替换**（docs/25 §6.3、§10.3）。本刀只保证服务端如实输出 `generation` + `cursor`。
- `sse_compat.stream_generation()` 保留为无 IO 的兜底常量 `1`（纯函数单测与不接 DB 的调用方使用），运行时不再调用它。

### 2.3 gap 标志语义

`page(after_seq, limit)` 响应新增 `gap: bool`：

| 条件 | `gap` |
|---|---|
| stream 有事件且 `after_seq + 1 < first_seq`（即 `after_seq < first_seq - 1`，`after_seq` 落后于现存最早事件，中间事件已因保留期裁剪不可取） | `true` |
| 连续 stream（`first_seq == 1`）、`after_seq` 在现存范围内、空 stream、未知 stream | `false` |

- 正常连续流（`first_seq == 1`）且 `after_seq >= 0` 时 `gap` 恒为 `false`——「从 0 开始拉全部」不是 gap。
- `follow` 的 `append` 帧沿用 `sse_compat.page_frame`，payload 带 `cursor`（`"<generation>:<seq>"`）。

## 3. 实现与文件清单

| 变更 | 文件 | 说明 |
|---|---|---|
| 改 | `backend/app/harness/sse_compat.py` | 新增纯函数 `stream_header(...)`；`baseline_frame` 增可选 `header` 参数（哨兵默认，向后兼容）；更新模块/函数 docstring（移除「header 不编造 TODO」）。 |
| 改 | `backend/app/harness/ledger_store.py` | 新增只读方法 `generation(stream_id)`（有 `chat` 投影行取 `schema_version`，否则 `1`）与只读辅助 `event_count(stream_id)`；**不改既有方法行为**。 |
| 改 | `backend/app/api/harness_events.py` | `follow_stream` 用 `store.generation`、查首事件与 `event_count` 构造 `header` 并传入 `baseline_frame`；`read_page` 用 `store.generation` 且响应新增 `gap`；更新 docstring。 |
| 新增 | `backend/tests/test_harness_v2_follow_header.py` | 8 个用例（真实 PG + ASGI，短超时手法）：空 stream `header=None`；3 条事件 header 元信息；chat 投影 `schema_version=2 → generation=2 / cursor 前缀 "2:"`；page `gap` true/false；纯函数 header/baseline 向后兼容。 |
| 适配 | `backend/tests/test_harness_v2_sse_compat.py` | 仅两处断言随契约扩展调整：follow baseline 的键集合加入 `header`；未知 stream 的 page 响应加入 `"gap": False`。**22 个既有用例仍全绿。** |
| 新增 | `docs/59-harness-v2-follow-header-and-generation.md` | 本文。 |

## 4. 验证（原样输出与 exit code）

> 环境：`backend/` 下执行，前置 `$env:UV_CACHE_DIR = Join-Path $env:TEMP 'codehive-r51-follow-uv-cache'`。本地 Postgres 可用。

### 命令 1（新用例）

```
$ uv run pytest -o addopts="" -rs tests/test_harness_v2_follow_header.py
============================= test session starts =============================
platform win32 -- Python 3.12.15, pytest-9.2.0, pluggy-1.7.0
rootdir: D:\Develop\Code project\agent_develop\CodeHive\backend
configfile: pyproject.toml
plugins: anyio-4.15.1, asyncio-1.4.1, cov-7.1.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=function, asyncio_default_test_loop_scope=function
collected 8 items

tests\test_harness_v2_follow_header.py ........                          [100%]

============================== 8 passed in 1.91s ==============================
EXIT_CODE=0
```

### 命令 2（回归：新 + 既有 sse_compat + ledger repository）

```
$ uv run pytest -o addopts="" -rs tests/test_harness_v2_follow_header.py tests/test_harness_v2_sse_compat.py tests/test_harness_v2_ledger_repository.py
============================= test session starts =============================
platform win32 -- Python 3.12.15, pytest-9.2.0, pluggy-1.7.0
rootdir: D:\Develop\Code project\agent_develop\CodeHive\backend
configfile: pyproject.toml
plugins: anyio-4.15.1, asyncio-1.4.1, cov-7.1.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=function, asyncio_default_test_loop_scope=function
collected 37 items

tests\test_harness_v2_follow_header.py ........                          [ 21%]
tests\test_harness_v2_sse_compat.py ......................               [ 81%]
tests\test_harness_v2_ledger_repository.py .......                       [100%]

============================== 37 passed in 3.42s ==============================
EXIT_CODE=0
```

> 其中 `test_harness_v2_sse_compat.py` 的 **22 个既有用例全绿**（8 个新用例 + 22 既有 + 7 个 ledger repository = 37）。

### 命令 3（ruff）

```
$ uv run ruff check app/harness/sse_compat.py app/harness/ledger_store.py app/api/harness_events.py tests/test_harness_v2_follow_header.py
All checks passed!
EXIT_CODE=0
```

### 命令 4（git status --short）

本仓库的 H2 绝大多数文件（含 `backend/app/harness/`、`backend/app/api/harness_events.py`、`backend/tests/test_harness_v2_sse_compat.py`、`docs/25`–`docs/58`）在当前分支均处于**未跟踪/未提交**状态（历史遗留），因此本切片的文件也以 `??` / 目录形式出现。与本切片直接相关的条目摘录如下（完整输出见交付报告）：

```
?? backend/app/harness/                      # 含改动的 sse_compat.py / ledger_store.py（目录整体未跟踪）
?? backend/app/api/harness_events.py         # 改动（文件未跟踪）
?? backend/tests/test_harness_v2_follow_header.py   # 新增
?? backend/tests/test_harness_v2_sse_compat.py      # 适配（文件未跟踪）
?? docs/59-harness-v2-follow-header-and-generation.md  # 新增（本文）
```

`git status --short` exit code：`0`。本切片未做任何 git 写操作。

## 5. 自审

- **既有 `test_harness_v2_sse_compat.py` 22 用例是否全绿**：是（命令 2 显示 `22 passed`，总 37 passed）。
- **是否真的没改既有方法行为**：`ledger_store.py` 仅**新增** `generation()` / `event_count()` 两个只读方法，既有 `append` / `page` / `latest_seq` / `window` / `put_projection` / `get_projection` / `delete_projection` / `rebuild_projection` / `verify_projection_consistency` 未改。`sse_compat.baseline_frame` 新增参数为可选（哨兵默认），不传时输出与旧版逐键一致。
- **是否越界**：未改 §5 列出的任何禁止文件；仅改 `sse_compat.py` / `ledger_store.py` / `harness_events.py`，新增测试与本文。对既有测试只做了**两处断言级的契约适配**（键集合加入 `header`、page 响应加入 `gap`），这是 opening frame / page 契约扩展的必然结果，未改任何既有测试行为语义。

## 6. 已知限制与后续

- **generation 仍是「投影代次」，不是独立的窗口代数**：没有 replace/compact 语义，也没有持久化 generation 维度；若投影未升级，`generation` 恒为 `1`。后续接 replace/compact 时应在 `ledger_events` 增加显式 generation 维度（或新增 `stream_generations` 表），并补「新 generation 原子替换窗口」的端到端测试。
- **`follow` 的 `generation` 在订阅时取一次**：本次流存续期间不变；若期间发生投影升级，客户端下次重连会拿到新 `generation` 而整窗替换。本刀不做流内 mid-stream 替换。
- **gap 只在 page 响应**：`append` 帧不带 `gap`；`follow` 的增量续读依赖 `cursor` 连续，保留期裁剪后的 gap 由客户端调用 `page(after_seq)` 检测。
- **`header` 不含模型/策略/快照版本**：这些尚无冻结契约，按「不编造」原则暂不加入。

---

## 原 docs/60 · Harness v2 · H1 ImpactGraph 切片（变更影响有界遍历 → EvidencePack.graph_paths）

## 1. 背景与范围

docs/25 §4.5 定义 `ImpactGraph`：**从 patch 的 changed symbols 出发，在活动快照上做有界遍历，
输出受影响测试、调用点、未解析边；结果作为 `EvidencePack.graph_paths` 进入 Tester/Reviewer**。
docs/25 §4.6 的 K 系列与 §11.1 I4 要求：代码上下文来自 `EvidencePack` 且带 `path/line/hash`。

本切片只交付 **H1 收口**所需的 `ImpactGraph` 只读有界遍历与其到 `graph_paths` 的映射：

- 新增 `backend/app/harness/impact_graph.py`；
- 新增 `backend/tests/test_harness_v2_impact_graph.py`（真实 PG 用例，唯一 `index_job_id` 清理）；
- 新增本文档 `docs/60-harness-v2-impact-graph.md`。

**明确不做**：不改 `knowledge.py` / `knowledge_invariants.py` / `models/*` / `alembic/*` /
`services/*` / `api/*` / `agents/*` / 前端 / `conftest.py` / `pyproject.toml`；不接
`prepare_chat` / AgentRun 调用链（docs 标注后续刀）；**不声称 H1 Phase 完成**。

## 2. 交付物

| 文件 | 说明 |
|---|---|
| `backend/app/harness/impact_graph.py` | `ImpactNode` / `ImpactResult` 数据类、`build_impact_graph` 有界 BFS、`impact_to_graph_paths`、`attach_impact_to_pack`、`is_test_path` |
| `backend/tests/test_harness_v2_impact_graph.py` | 11 个用例：距离/顺序、深度限制、节点上限截断、方向、悬空边、确定性、graph_paths 形状、pack 不可变、空输入、路径模式、frozen 校验 |
| `docs/60-harness-v2-impact-graph.md` | 本文件 |

## 3. 设计与实现要点

### 3.1 数据结构（frozen dataclass）

- `ImpactNode`：`symbol_id`、`qualified_name`、`path`、`start_line`、`distance`、`relation_kind`。
- `ImpactResult`：`changed`（输入 changed symbol ids）、`nodes`（按 `distance` 升序、同距离按
  `qualified_name` 排序）、`affected_tests`、`unresolved_edges`、`truncated`、`max_depth`。

### 3.2 有界 BFS

`build_impact_graph(session, *, index_job_id, changed_symbol_ids, max_depth=2, max_nodes=50,
test_relation_kinds=("test",), direction="incoming")`：

- 只读 `Relation` 表；对每个访问节点按 `direction` 取邻居：
  - `incoming`（默认）：找“指向 changed 的调用者”（`Relation.target_symbol_id == current` → 邻居 = `source_symbol_id`）；
  - `outgoing`：找被调用者（`source_symbol_id == current` → 邻居 = `target_symbol_id`）；
  - `both`：双向。
- 硬边界：`depth ≤ max_depth` 且节点数 `≤ max_nodes`；命中 `max_nodes` 置 `truncated=True` 并停止。
- join `Symbol` + `RepoFile` 取 `qualified_name` / `path` / `start_line`。
- 受影响测试：节点 `relation_kind ∈ test_relation_kinds` **或** 路径命中测试文件模式
  （`test_*.py`、`*_test.py`、`tests/`、`src/test/`、`*Test.java` 等，见 `is_test_path`）。

### 3.3 悬空边（不静默丢弃）

无论遍历方向如何，从访问节点出发的悬空出边都会被登记进 `unresolved_edges`，每条形如
`{"from", "to", "kind", "reason"}`（全部为字符串），`reason` 取值包括：
`unresolved_target`（`target_symbol_id` 为空）、`target_symbol_missing`、
`target_cross_index_job`（跨 `index_job`）、`source_symbol_missing` / `source_cross_index_job`。
以 `relation.id` 去重，最终按 `(from, to, kind, reason)` 排序。

### 3.4 确定性

- 种子按 `symbol_id` 字符串排序入队；每层命中关系先按
  `(source_symbol_id, target_symbol_id, type, id)` 排序，候选邻居再按 `(symbol_id, relation_kind)` 排序；
- 最终 `nodes` 按 `(distance, qualified_name, symbol_id)` 全序排序，`unresolved_edges` 亦排序；
- 因此同样输入两次调用**逐字段一致**，且即便触发 `max_nodes`，截断边界仍可复现。

### 3.5 映射到 EvidencePack.graph_paths

`impact_to_graph_paths(result)` 把每个 `ImpactNode` 扁平化为
`{"from", "to", "kind", "path", "line"}`（全部字符串）：`from` 为受影响符号 id（可回查 `Symbol` 表），
`to` 为其 `qualified_name`，`kind` 为进入该节点的关系类型，`path`/`line` 为定义位置。

`attach_impact_to_pack(pack, result)` 返回**替换 graph_paths 的新 `EvidencePack`**，不修改原对象。
说明：`build_evidence_pack` 当前**没有** `graph_paths` 形参（读 `knowledge.py` 确认），
故在 H0 `EvidencePack` 契约上直接用 `model_copy(update=...)` 完成，不触碰 `knowledge.py`。

## 4. 验证记录

环境：Windows / Python 3.12.15 / pytest 9.2.0；`backend/` 下 `uv run`，前置
`$env:UV_CACHE_DIR = Join-Path $env:TEMP 'codehive-r52-impact-uv-cache'`。
本机 Postgres 可用，真实 PG 用例全部执行（无 skip）。

### 4.1 命令 1：ImpactGraph 测试

命令：

```text
uv run pytest -o addopts="" -rs tests/test_harness_v2_impact_graph.py
```

输出：

```text
============================= test session starts =============================
platform win32 -- Python 3.12.15, pytest-9.2.0, pluggy-1.7.0
rootdir: D:\Develop\Code project\agent_develop\CodeHive\backend
configfile: pyproject.toml
plugins: anyio-4.15.1, asyncio-1.4.1, cov-7.1.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=function, asyncio_default_test_loop_scope=function
collected 11 items

tests\test_harness_v2_impact_graph.py ...........                        [100%]

============================= 11 passed in 2.05s ==============================
```

exit code: `0`

### 4.2 命令 2：回归（ImpactGraph + knowledge + knowledge_invariants）

命令：

```text
uv run pytest -o addopts="" -rs tests/test_harness_v2_impact_graph.py tests/test_harness_v2_knowledge.py tests/test_harness_v2_knowledge_invariants.py
```

输出：

```text
============================= test session starts =============================
platform win32 -- Python 3.12.15, pytest-9.2.0, pluggy-1.7.0
rootdir: D:\Develop\Code project\agent_develop\CodeHive\backend
configfile: pyproject.toml
plugins: anyio-4.15.1, asyncio-1.4.1, cov-7.1.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=function, asyncio_default_test_loop_scope=function
collected 46 items

tests\test_harness_v2_impact_graph.py ...........                        [ 23%]
tests\test_harness_v2_knowledge.py .........                             [ 43%]
tests\test_harness_v2_knowledge_invariants.py .......................... [100%]

============================= 46 passed in 1.39s ==============================
```

exit code: `0`

### 4.3 命令 3：ruff

命令：

```text
uv run ruff check app/harness/impact_graph.py tests/test_harness_v2_impact_graph.py
```

输出：

```text
All checks passed!
```

exit code: `0`

### 4.4 命令 4：git status --short

命令：

```text
git status --short
```

输出（本切片新增项已包含在 `?? backend/app/harness/`、`?? backend/tests/test_harness_v2_impact_graph.py`；
工作区另含其他并行切片的未跟踪/已修改文件，非本切片改动）：

```text
 M README.md
 M backend/app/agents/chat_tools.py
 M backend/app/agents/orchestrator.py
 M backend/app/kb/retrieval.py
 M backend/app/main.py
 M backend/app/models/__init__.py
 M backend/app/services/chat/answer.py
 M backend/app/services/chat/prepare.py
 M backend/app/services/chat/stream.py
 M backend/app/services/chat/types.py
 M backend/tests/test_chat_contract.py
 M backend/tests/test_chat_tools.py
 M docs/00-index.md
 M docs/06-multi-agent.md
 M frontend/src/features/chat/AiPanel.tsx
 M frontend/src/features/runs/RunDetailPage.tsx
 M frontend/src/lib/api.ts
 M frontend/src/lib/types.ts
?? backend/alembic/versions/a7d3f9c1e5b8_add_knowledge_and_command_tables.py
?? backend/alembic/versions/c4e8b2f6a1d9_add_approval_requests.py
?? backend/alembic/versions/c9d4e7a2b8f5_add_benchmark_runs_v2.py
?? backend/alembic/versions/e5b0c9d2a7f1_add_run_and_assembly_tables.py
?? backend/alembic/versions/f1c8e3a5d7b2_add_ledger_persistence.py
?? backend/app/api/harness_commands.py
?? backend/app/api/harness_events.py
?? backend/app/harness/
?? backend/app/models/approval.py
?? backend/app/models/benchmarks_v2.py
?? backend/app/models/knowledge.py
?? backend/app/models/ledger.py
?? backend/app/models/runs.py
?? backend/app/services/chat/ledger_hook.py
?? backend/tests/fixtures/
?? backend/tests/test_harness_v2_api_commands.py
?? backend/tests/test_harness_v2_approval_store.py
?? backend/tests/test_harness_v2_assembly.py
?? backend/tests/test_harness_v2_benchmark_v2.py
?? backend/tests/test_harness_v2_chat_ledger.py
?? backend/tests/test_harness_v2_chat_ledger_hook.py
?? backend/tests/test_harness_v2_contracts.py
?? backend/tests/test_harness_v2_evidence_adapter.py
?? backend/tests/test_harness_v2_follow_header.py
?? backend/tests/test_harness_v2_impact_graph.py
?? backend/tests/test_harness_v2_knowledge.py
?? backend/tests/test_harness_v2_knowledge_invariants.py
?? backend/tests/test_harness_v2_knowledge_tables.py
?? backend/tests/test_harness_v2_ledger.py
?? backend/tests/test_harness_v2_ledger_repository.py
?? backend/tests/test_harness_v2_ledger_store.py
?? backend/tests/test_harness_v2_model_messages.py
?? backend/tests/test_harness_v2_presets.py
?? backend/tests/test_harness_v2_projections.py
?? backend/tests/test_harness_v2_replay_e2e.py
?? backend/tests/test_harness_v2_run_engine.py
?? backend/tests/test_harness_v2_run_governance.py
?? backend/tests/test_harness_v2_run_recorder.py
?? backend/tests/test_harness_v2_run_store.py
?? backend/tests/test_harness_v2_run_tables.py
?? backend/tests/test_harness_v2_sandbox.py
?? backend/tests/test_harness_v2_sse_compat.py
?? backend/tests/test_harness_v2_sse_ingest.py
?? backend/tests/test_harness_v2_tool_bridge.py
?? backend/tests/test_harness_v2_tool_pipeline.py
?? backend/tests/test_harness_v2_write_chain_e2e.py
?? backend/tests/test_harness_v2_write_gate.py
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
?? docs/44-harness-v2-h5-projections-and-endpoints.md
?? docs/45-harness-v2-assembly-governance.md
?? docs/46-harness-v2-run-and-assembly-tables.md
?? docs/47-harness-v2-replay-and-e2e.md
?? docs/48-harness-v2-run-store.md
?? docs/49-harness-v2-sse-ingest-and-messages-writer.md
?? docs/50-harness-v2-tool-bridge.md
?? docs/51-harness-v2-benchmark-v2.md
?? docs/52-harness-v2-write-gate-bridge.md
?? docs/53-harness-v2-api-v2-commands.md
?? docs/54-harness-v2-h5-frontend-trajectory.md
?? docs/55-harness-v2-write-chain-e2e.md
?? docs/56-harness-v2-h5-aipanel-seats.md
?? docs/57-harness-v2-model-messages-projection.md
?? docs/58-harness-v2-run-recorder.md
?? docs/59-harness-v2-follow-header-and-generation.md
?? docs/60-harness-v2-impact-graph.md
?? frontend/pnpm-lock.yaml
?? frontend/src/features/chat/seats/
?? frontend/src/features/runs/TrajectoryPanel.test.tsx
?? frontend/src/features/runs/TrajectoryPanel.tsx
```

exit code: `0`

## 5. 边界与后续

- 本切片只做只读图遍历与 `graph_paths` 映射，**未**接入 `prepare_chat` / AgentRun 调用链；
- `graph_paths` 只是 `nodes` 的扁平投影（不含完整逐边 provenance），逐边路径留待后续刀；
- 不声称 H1 Phase 完成。

---

## 原 docs/61 · Harness v2 H5 第四刀：RunDetailPage 的 run 状态轮询改为优先消费 trajectory projection（保留 fallback）

状态：**DONE**

## 1. 背景与范围

RunDetailPage 原先只靠 `api.getRun` 的 1.8s 轮询拿 run 状态
（`RunDetailPage.tsx:74-77`）。docs/54 已挂上 trajectory projection 的只读查询与
`TrajectoryPanel`（props-only），但页面「状态徽章」仍只认 `getRun` 的
`detail.status`，没有把 projection 的状态暴露为 run 状态的优先来源。

本刀只改一件事：**run 状态徽章与 Trajectory 区优先消费 trajectory projection；
projection 为空时回退到既有 `api.getRun` 渲染，行为不变。**

明确不做：不动 `useChatSession.ts`、`api.ts`、`sse.ts`、`store/*`、后端；
不做 messages projector / follow 消费 / SessionClient；不声称 H5 Phase 完成；
不碰 `docs/25`–`docs/60`、`README.md`、`docs/00-index.md`、`docs/06-multi-agent.md`。

后端事实（binding）：`GET /api/harness/streams/{run_id}/projection/trajectory` 返回
`{stream_id,target,last_seq,schema_version,state}`，`state={run_id,status,nodes,settlement,last_seq}`；
**run 的 `stream_id == run_id`**；run 事件由 `run_recorder` 在 run 结束后写入，新 run 有数据、
历史 run 为空（空 state：`status:null`、`nodes:{}`、`last_seq:0`）。

## 2. 切换语义（projection 优先 / getRun fallback）

在 `RunDetailPage.tsx` 的数据派生处（`:186-188`）：

```ts
const projectionState = trajectory.data?.state ?? null;
const projectionStatus = projectionState?.status ?? null;
const runStatus = projectionStatus ?? detail.status;
```

- **优先**：`projectionStatus`（= `state.status`）非空时，状态徽章（`:271` 的
  `data-testid="run-status-badge"`，内部仍是既有 `StatusBadge`，复用既有视觉、不重做页面）
  显示 projection 的 run 状态；`TrajectoryPanel`（`:341-345`）以 `projectionState` 渲染节点轨迹。
- **fallback**：`projectionStatus` 为空（`status == null`，对应 `last_seq == 0` 的历史 run /
  引擎未接线场景）时，`runStatus` 落回 `detail.status`，即既有 `api.getRun` 的渲染路径——
  徽章与 modification 前完全一致；`TrajectoryPanel` 走 docs/54 的既有空态分支
  （`TrajectoryPanel.tsx:93-101`），不白屏、不报错。
- **仅覆盖「状态徽章 / Trajectory 区」**：其余区块（AgentFlow、delegations、diff、tests、
  answer、trace、spec、ledger、evidence、reviewer、budget、PrPanel）仍全部读 `detail`
  （`getRun`），未改。`waiting_approval` 的审批按钮、`failed` 的 Resume 按钮也仍按
  `detail.status` 判断（不在本刀覆盖范围，保持原样）。

### 2.1 轮询节奏（终态停止 refetch）

抽成纯函数 `trajectoryRefetchInterval(status)`（`RunDetailPage.tsx:39-53`），查询挂载点
`:119` 直接调用：

```ts
refetchInterval: (query) => trajectoryRefetchInterval(query.state.data?.state.status),
```

- 非终态（`running` / `pending` / 其它未知值 / `null`）→ 返回 `1800`，1.8s 继续轮询，
  与既有 `api.getRun` 节奏对齐；
- 终态 `completed` / `failed` / `cancelled` / `superseded` / `needs_human`
  （`TRAJECTORY_TERMINAL`，`:37`）→ 返回 `false`，停止 refetch，避免 run 结束后空转。

### 2.2 不删既有 `api.getRun`

`getRun` 查询（`:74-82`）保留不动——fallback 需要它；而且页面大多数区块仍消费 `detail`。
本刀只增加 projection 对「状态徽章」的优先覆盖，不改既有查询。

## 3. 文件清单（`文件:行号`）

改动（1）：

- `frontend/src/features/runs/RunDetailPage.tsx`
  - `:39-53` 新增导出纯函数 `trajectoryRefetchInterval`（终态 → `false`，非终态 → `1800`）；
  - `:112-120` trajectory `useQuery` 的 `refetchInterval` 改为调用该纯函数（查询本身沿用 docs/54）；
  - `:183-188` 新增 `projectionState` / `projectionStatus` / `runStatus` 派生；
  - `:270-273` 状态徽章用 `runStatus`（外包 `span data-testid="run-status-badge"`，无视觉变化）；
  - `:341-345` `TrajectoryPanel` 的 `state` 改传 `projectionState`（原为 `trajectory.data?.state ?? null`，等价）。

新建（1）：

- `frontend/src/features/runs/RunDetailPage.test.tsx`：12 个用例——页面级 3 个
  （projection 有数据覆盖徽章 + 渲染节点；projection 为空回退 getRun 且不退化；
  空 projection + `waiting_approval` 严格 fallback），以及 `trajectoryRefetchInterval`
  9 个（5 个终态 → `false`，`running`/`pending`/`null`/`undefined` → `1800`）。

未改 `TrajectoryPanel.tsx`：其既有空态分支（`TrajectoryPanel.tsx:93-101`，文案
「Harness v2 运行轨迹暂无事件（引擎接线后填充）」）已充当 fallback 提示，最小改动原则下无需改动。

新建文档（1）：

- `docs/61-harness-v2-h5-run-detail-projection.md`（本文件）。

> `git status` 里其余前端改动（`AiPanel.tsx`、`api.ts`、`types.ts`、`TrajectoryPanel*`、
> `e2e/harness-trajectory.spec.ts`、`pnpm-lock.yaml`、`chat/seats/`）来自更早的 H5 刀
> （docs/54 / docs/56 等），非本刀产生。本刀相对工作树的新增 delta 只有
> `RunDetailPage.tsx`（由 docs/54 版本再改）与新建的 `RunDetailPage.test.tsx`。

## 4. 验证（原样命令、输出与 exit code）

> 本机 PATH 无 pnpm，使用 DSH 运行时自带 pnpm（`...dependencies\pnpm\bin\pnpm.mjs`），
> 等价于 `pnpm run typecheck` / `pnpm test`。

### 命令 1：`pnpm run typecheck`

```text
$ tsc --noEmit
EXIT=0
```

exit code **0**，无错误输出。

### 命令 2：`pnpm test`（vitest run 全量）

```text
 Test Files  31 passed (31)
      Tests  109 passed (109)
   Start at  01:52:06
   Duration  8.39s (environment 62%, setup 18%, tests 10%, import 7%, transform 3%, worker 1%)
EXIT=0
```

exit code **0**，汇总行 `Tests 109 passed (109)`（既有 97 + 本刀新增 12）。

### 命令 3：`git status --short -- frontend`

```text
 M frontend/src/features/chat/AiPanel.tsx
 M frontend/src/features/runs/RunDetailPage.tsx
 M frontend/src/lib/api.ts
 M frontend/src/lib/types.ts
?? frontend/e2e/harness-trajectory.spec.ts
?? frontend/pnpm-lock.yaml
?? frontend/src/features/chat/seats/
?? frontend/src/features/runs/RunDetailPage.test.tsx
?? frontend/src/features/runs/TrajectoryPanel.test.tsx
?? frontend/src/features/runs/TrajectoryPanel.tsx
EXIT=0
```

## 5. fallback 不退化：以测试/断言证明

`RunDetailPage.test.tsx` 用页面级渲染（mock `api` + 最小 stub 子组件）证明：

1. **projection 有数据 → 用 projection 状态**：`getRun.status="running"`、projection
   `state.status="completed"` 时，`getByTestId("run-status-badge")` 内文本为
   `completed`、且 `running` 不在该徽章内；同页出现 projection 节点 `node-planner`。
2. **projection 空 → 走 fallback（原有 getRun 渲染）**：projection 空时，
   徽章文本为 `getRun` 的 `running`；`TrajectoryPanel` 显示既有空态文案
   「Harness v2 运行轨迹暂无事件（引擎接线后填充）」，且 `agent-flow-stub`、
   `pr-panel-stub` 仍在、无 `node_id` 节点表——即历史 run 不变空白、不报错。
3. **严格 fallback**：projection 空 + `getRun.status="waiting_approval"` 时徽章显示
   `awaiting approval`（`StatusBadge` 既有标签），证明空 projection 下不误用 projection。
4. **终态停止 refetch**：`trajectoryRefetchInterval` 对 5 个终态均返回 `false`，
   对 `running`/`pending`/`null`/`undefined` 返回 `1800`。

组件级旧测试（`TrajectoryPanel.test.tsx` 7 例）继续全绿，说明空态/节点表/settlement
渲染未因本刀改变。

## 6. 明确未完成

- 生产数据仍多为空态：`RunEngineCore → orchestrator` 接线不在本刀；接线后本页无需再改
  即可用 projection 状态覆盖徽章。
- 页面仅在「状态徽章 / Trajectory 区」消费 projection；`AgentFlow`/审批/Resume 等仍按
  `detail.status`（有意为之，避免越界改动其它区块语义）。
- e2e（`page.route("**/api/harness/**")`）未在本刀补断言：待 engine 接线、有稳定真实
  数据形状后再补，避免 mock 出后端尚未产生的形状。
- i18n：`TrajectoryPanel` 文案仍为字面量（沿 docs/54 决定），未改 `messages.ts`。
- 未声称 H5 Phase 完成。

## 7. 自审

- **是否越界**：只改 `RunDetailPage.tsx` 并新增其测试与本文档。未触 `api.ts`/`types.ts`/
  `TrajectoryPanel.tsx`/`useChatSession.ts`/`sse.ts`/`store/*`/后端/`docs/25`–`60`/
  `README.md`/`docs/00-index.md`/`docs/06-multi-agent.md`。`TrajectoryPanel.tsx` 虽在
  交付物「可选改」范围内，但因既有空态已足够，按最小改动不动。
- **fallback 是否真保证不退化**：是。见 §5 三项页面级断言——空 projection 时徽章回到
  `detail.status`、轨迹面板显示既有空态、其它区块全部照常；新旧 109 测试全绿。
- **一处结构调整**：为便于单测「终态停止 refetch」且不依赖假计时器，把 refetch 判定
  抽成导出纯函数 `trajectoryRefetchInterval`；查询仍以一行调用它，语义等价。

---

## 原 docs/62 · Harness v2 · messages 兼容投影（projector 机制 + 与既有 writer 等价验证）

> 范围：H2 收口 5。**不切换 messages 写入路径**，只实现「ledger → messages 行」的投影
> pure function、幂等对账服务 `MessageProjector`，并用真实 Postgres 测试证明
> 「projector 重放结果 == 现有 persist 写入结果」。切换 writer 留后续刀。
>
> 依据：`docs/25` §9.2（旧 messages 迁移期投影）与 §6.1 / §6.2（统一事件真源、
> 投影表）。本刀**不声称 H2 Phase 完成**：等价性已证，写入路径切换待后续。

## 1. 目标与裁决

lead 裁决（binding）：docs/25 §9.2 要求「旧 messages 在迁移期由 projector 写；同一
字段只有一个 writer」。本刀不做双写、不切 writer，只做三件事：

1. 实现 `messages_fold`：从 session 消息事件重放出 `messages` 行结构的 **纯函数**；
2. 实现幂等对账服务 `MessageProjector`：能把某 conversation 的 `messages` 表按 ledger
   重放结果重建 / reconcile；`reconcile` 只读比对、不写库；
3. 用真实测试证明「projector 重放结果 == 现有 persist 写入结果」，为后续「切换
   writer」提供可验证前提。

**persist.py 一行未改**；`ledger_hook.py`、`chat_ledger.py`、`chat_turn_events`
payload、`models/*`、`alembic/*`、`services/chat/*`、`api/*`、`agents/*`、前端、
`conftest.py`、`pyproject.toml` 均未改动。

## 2. 设计

### 2.1 `messages_fold`（纯函数）

输入事件需同时满足：`model_visible=True`、`stream_kind=SESSION`、`type ∈
{user/message, assistant/message}`。`role` 由 actor 映射：`user`/`human` → `user`，
`agent` → `assistant`；其余 actor 忽略（不猜）。

产出：

```python
{
  "messages": [
    {"event_id", "seq", "role", "content", "citations", "changed_files",
     "token_usage", "created_at"}
  ],
  "last_seq": int,
}
```

- `content`：`payload["text"]` → `payload["content"]` → `""`；
- `citations` / `changed_files`：payload 缺失回落 `[]`；
- `token_usage`：payload 缺失回落 `None`；
- **不含 `steps` / `todos`**：当前 `chat_turn_events` 的 payload 只含
  `{"text": ...}`，本刀不臆造（docs 标注，待事件 payload 扩展后再投影）；
- 确定性：按 `event.seq` 二分插入（`bisect.insort`），任意重放顺序结果一致；
  `last_seq` 用 `max` 累进。

注册：`MESSAGES_TARGET = "messages-projection"`。`projections.py` 的
`register_default_projections` 在**未注册时**补注册 `MESSAGES_TARGET: messages_fold`，
重复调用幂等，既有 fold 行为不变。

### 2.2 `MessageProjector`

- `project(conversation_id, *, workspace_id, created_at=None)`：从 `LedgerStore.window`
  重放 `messages_fold`，对每条投影消息做幂等 upsert；不 commit、内部 flush。返回
  `{"projected": n, "created": n, "matched": n}`。
- `reconcile(conversation_id)`：只读比对「ledger 投影」与「messages 表现存行」，
  返回 `missing_in_db` / `extra_in_db` / `content_mismatch`，**不写库、不 flush**。
- 写字段边界：已有行上只覆盖 `role` / `content`，并对 payload **确实携带**的非空
  `citations` / `changed_files` / `token_usage` 才覆盖——避免用缺失字段的空值抹掉
  writer 已写数据；`steps` / `todos` 保持原样（本刀不投影）。

## 3. 对齐键选择与理由

`backend/app/models/chat.py` 的 `Message` **没有 `event_id` 列**，也**没有 `seq`
列**（列：`id / conversation_id / role / content / citations / steps / todos /
changed_files / agent_run_id / tokens_in / tokens_out / created_at / updated_at`）。

因此采用「**同 conversation 下按 `(created_at, id)` 排序后的位置**」作为对齐键：
`seq` 升序的第 i 条投影消息 ↔ `messages` 表排序后的第 i 行。理由：

1. 模型没有可直接对齐事件的列；在不改 `models/*`、不加迁移的本刀约束下，位置对齐
   是唯一无需新增字段的方案；
2. 真实 `/chat` 路径里，用户消息在 `prepare_chat` 里先独立 `commit`（`prepare.py:468`），
   助手消息在后续事务写（`persist._save_assistant`），两者 `created_at` 落在不同
   事务，按时间排序稳定；
3. `MessageProjector` 新建行时显式写 `created_at = base + seq 微秒`，保证同一会话
   内多行按 `seq` 稳定排序，重复 `project` 时位置对齐不漂移（幂等前提）；
4. 局限（如实标注）：若某写入路径在一次事务内批量写多条消息，`created_at` 可能相同
   （Postgres `now()` 取事务时间），位置对齐退化为 `id` 随机序。当前 `/chat` 主链路
   不触发此情况；后续若补 `event_id` 列或事件序列列，应改为按事件 id 对齐。

`reconcile` 的比对口径只含 `role` / `content`：其余字段当前不在事件 payload 里，
projector 不重建它们（见 §2.1 / §5）。

## 4. 验证（真实 Postgres，原样输出）

命令 1（本刀用例）：

```text
$ uv run pytest -o addopts="" -rs tests/test_harness_v2_messages_projection.py
============================= test session starts =============================
platform win32 -- Python 3.12.15, pytest-9.2.0, pluggy-1.7.0
rootdir: D:\Develop\Code project\agent_develop\CodeHive\backend
configfile: pyproject.toml
plugins: anyio-4.15.1, asyncio-1.4.1, cov-7.1.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=function, asyncio_default_test_loop_scope=function
collected 6 items

tests\test_harness_v2_messages_projection.py ......                      [100%]

============================== 6 passed in 0.87s ==============================
EXIT=0
```

命令 2（回归，含既有 projections / chat ledger / ledger hook）：

```text
$ uv run pytest -o addopts="" -rs tests/test_harness_v2_messages_projection.py tests/test_harness_v2_projections.py tests/test_harness_v2_chat_ledger_hook.py tests/test_harness_v2_chat_ledger.py
============================= test session starts =============================
platform win32 -- Python 3.12.15, pytest-9.2.0, pluggy-1.7.0
rootdir: D:\Develop\Code project\agent_develop\CodeHive\backend
configfile: pyproject.toml
plugins: anyio-4.15.1, asyncio-1.4.1, cov-7.1.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=function, asyncio_default_test_loop_scope=function
collected 35 items

tests\test_harness_v2_messages_projection.py ......                      [ 17%]
tests\test_harness_v2_projections.py ..............                      [ 57%]
tests\test_harness_v2_chat_ledger_hook.py .......                        [ 77%]
tests\test_harness_v2_chat_ledger.py ........                            [100%]

============================== 35 passed in 1.97s ==============================
EXIT=0
```

命令 3（ruff）：

```text
$ uv run ruff check app/harness/messages_projection.py app/harness/projections.py tests/test_harness_v2_messages_projection.py
All checks passed!
EXIT=0
```

命令 4（`git status --short`）：见 §6 末尾（仅新增本刀文件，未改动禁止范围；工作区
另有其它子代理的既有改动，与本刀无关）。

### 4.1 等价性证明结论

`test_projector_rebuild_matches_persist_writer`：

1. 用真实 persist 路径写两条 messages 行——用户 `Message` + `_save_assistant`
   （无 citations / steps），并快照其 `role / content / citations / steps / todos /
   changed_files / tokens_in / tokens_out`；
2. 用真实 `record_turn_safely` 把同一轮写成 2 条 session 事件（payload
   `{"text": ...}`）；
3. 删除 messages 行，`MessageProjector.project` 从 ledger 全量重建 → 重建快照与
   writer 快照**逐字段相等**；`reconcile` 返回三项全空。

即：对本刀覆盖的字段（`role + content + 顺序`），projector 重放与现有 writer
等价。其余字段因事件 payload 未携带，不在本次等价性口径内（§5）。

## 5. 边界与后续（明确不做）

- **不切换 messages 写入路径**：`persist.py` 零改动，`/chat` 仍走旧 writer；本刀
  只提供可验证的投影/对账机制。切换 writer（并保证「同一字段只有一个 writer」）
  是后续刀。
- `citations` / `steps` / `todos` / `changed_files` / `token_usage` 当前不在
  `chat_turn_events` payload 里：`messages_fold` 按合同输出空值，projector **不臆造**、
  也不覆盖 writer 已写的同类字段。要让这些字段也由 ledger 重建，需先扩展事件
  payload（后续刀）。
- 不声称 H2 Phase 完成；docs 明确「等价性已证、writer 切换待后续」。
- **过渡期双 writer 的边界（不变量测试口径）**：生产 writer 唯一——`/chat` 的
  `messages` 仍只由 `services/chat/persist.py` 写（另有 `prepare` / `fork` /
  `api/agents` 既有写点）。本刀新增的 `harness/messages_projection.py` 是**非生产
  writer**，写入只发生在显式调用 `MessageProjector.project` 时、生产请求路径未启用。
  「同一字段只有一个 writer」在**生产路径**仍成立；`tests/test_harness_v2_sse_ingest.py`
  的不变量测试因此从「封闭集」升级为「**显式白名单 + 生产/非生产分层**」：白名单
  逐一登记每个允许写 `messages` 的文件（生产集合 + 非生产集合），多一个少一个都
  失败，并非放宽成永远通过。切换 writer（让 projector 成为生产 writer、并保证同一
  字段只有一个 writer）属后续刀。详见 §7。

## 6. 文件清单

- 新增 `backend/app/harness/messages_projection.py`：`messages_fold` +
  `MessageProjector` + `MESSAGES_TARGET`。
- 最小改 `backend/app/harness/projections.py`：导入并在 `register_default_projections`
  补注册 `MESSAGES_TARGET`（幂等，既有行为不变）。
- 新增 `backend/tests/test_harness_v2_messages_projection.py`：6 个真实 PG 用例。
- 新增本文档 `docs/62-harness-v2-messages-projection.md`。

`git status --short`（本刀相关新增项；整个 `backend/app/harness/` 在基线里尚未纳入
跟踪，故目录整体显示为 `??`，其中含新增 `messages_projection.py` 与最小改动的
`projections.py`）：

```text
?? backend/app/harness/                                   # 含 messages_projection.py（新增）+ projections.py（补注册）
?? backend/tests/test_harness_v2_messages_projection.py
?? docs/62-harness-v2-messages-projection.md
```

`backend/app/services/chat/persist.py` **不在 `git status` 变更列表中 → 零改动**；
`docs/25`–`61`、`README.md`、`docs/00-index.md`、`docs/06-multi-agent.md` 等禁止范围
本刀未触碰。

## 7. 过渡期双 writer 与不变量测试白名单

docs/25 §9.2 要求「旧 messages 在迁移期由 projector 写；同一字段只有一个 writer」。
本刀只交付投影/对账机制、**不切换 writer**，因此过渡期存在**两个写 `messages` 的
事实源**，需要在不变式测试里显式登记、分层：

| 层 | 文件 | 说明 |
| --- | --- | --- |
| 生产 writer | `services/chat/persist.py` | `/chat` 唯一主 writer（`_save_assistant` + interject），**生产路径唯一** |
| 生产 writer（既有） | `services/chat/prepare.py`、`services/chat/fork.py`、`api/agents.py` | 既有写点：user 消息、fork 复制、AgentRun 占位消息 |
| 非生产 writer | `harness/messages_projection.py` | docs/62 `MessageProjector.project`，**只在显式调用时** upsert，生产请求路径未启用 |

不变量测试 `tests/test_harness_v2_sse_ingest.py::test_messages_writers_are_a_closed_set`
的口径：

1. **显式白名单**：扫描 `app/` 下所有 `Message(` 出现点（排除 `class Message(`），
   结果必须与 `_ALLOWED_MESSAGE_WRITERS = 生产集合 ∪ 非生产集合` **集合相等且个数
   相等**——白名单必须列出每个允许写 `messages` 的文件，多一个少一个都失败；
2. **生产/非生产分层**：生产 writer 集合固定（`persist.py` 必在其中）；`harness/`
   下只允许出现显式登记的非生产投影 writer（当前仅 `harness/messages_projection.py`），
   不得散落其它写点；
3. **不是放宽成永远通过**：原断言是「封闭集恰好 4 项」，现改为「恰好等于显式
   白名单」；新增写点仍会让测试失败，必须先在此登记并说明分层归属。

「同一字段只有一个 writer」在**生产路径**仍成立（`persist.py`）；投影 writer 与生产
writer 的合并（切换 writer）属后续刀，届时须同步收敛本白名单与 §5 口径。

---

## 原 docs/63 · Harness v2 H5 第五刀：Playwright e2e — TrajectoryPanel 断线/空态/终态渲染

状态：**DONE**（7 用例全 mock 真实运行通过；`pnpm run typecheck` 0 错误）。§6 为本轮补充的
H5 退出条件 #2 证据（断线重连 / 审批刷新 / 证据恢复），仍只在既有 spec 内追加用例。

> 证据前缀：`CH:` = 本仓库；`CH:docs/44` = H5 projection 后端切片；`CH:docs/54` = H5 前端 TrajectoryPanel 第一刀。
> 措辞保守：本文只声称「**TrajectoryPanel 的 e2e 渲染覆盖已补齐（全 mock）**」，
> **不声称 H5 Phase 完成**（未完成项见 §5）。

## 1. 交付物

| 文件 | 动作 | 说明 |
|---|---|---|
| `CH:frontend/e2e/harness-trajectory.spec.ts` | 新建（本轮追加用例） | 7 个 e2e 用例，全 mock 后端（`page.route("**/api/**")`），沿用 `CH:frontend/e2e/workbench.spec.ts` 的权威 mock 手法。§6 追加 3 个：断线重连 / 审批刷新 / 证据恢复 |
| `CH:docs/63-harness-v2-h5-e2e-trajectory.md` | 新建 | 本文档 |

**未改动**：`CH:frontend/src/features/runs/TrajectoryPanel.tsx`（已自带 `data-testid="trajectory-panel"`，无需加 testid，避免与并行切片冲突）、
`CH:frontend/src/features/runs/RunDetailPage.tsx`、`CH:frontend/playwright.config.ts`、后端、
`useChatSession.ts` / `api.ts` / `sse.ts` / `store/*`、`docs/25`–`62`、`README.md`、`docs/00-index.md`、`docs/06-multi-agent.md`。
未做任何 git 写操作、未删除任何已有文件。

## 2. 覆盖矩阵

被测端点：`GET /api/harness/streams/{stream_id}/projection/trajectory`
（`stream_id == run_id`；响应 envelope `{stream_id,target,last_seq,schema_version,state}`，`state` 形状见 `CH:docs/44` §3.1）。

| # | 用例 | projection mock 返回 | 核心断言（语义选择器） |
|---|---|---|---|
| 1 | 空态 | `state:{run_id:null,status:null,nodes:{},settlement:null,last_seq:0}`、`last_seq:0` | `getByTestId("trajectory-panel")` 可见；`getByText(/暂无事件/)` 可见；`getByText(/last_seq 0/)` 可见；**`console` error / `pageerror` 为空**（过滤静态资源 404 噪声） |
| 2 | 终态 | `status:"completed"` + `node-plan` / `node-implement` 两个 `completed` 节点、`last_seq:9` | status 徽章 `getByText("completed",{exact:true}).first()`；`getByRole("row",{name:/node-plan/})`、`{name:/node-implement/}` 含 `completed`；表头 `columnheader` `node_id`/`error` 可见 |
| 3 | 失败态 | `status:"failed"` + `node-implement` 带 `error:"RuntimeError: boom: node failed"` | `getByText("failed",{exact:true}).first()`；对应 node 行含 `failed`；`getByText("RuntimeError: boom: node failed")` 可见 |
| 4 | 接口 500 降级 | projection 端点返回 **HTTP 500**（`{detail:"database exploded"}`） | 页面不白屏：`getByRole("heading",{name:"Implement the change"})` 可见；轨迹面板降级为空态 `getByText(/暂无事件/)` 可见 |

设计要点：
- 全部断言走 `getByRole` / `getByText` / `getByTestId`，无脆弱 CSS 链；
- 用例 4 验证「projection 单点失败不影响其余 run 内容」：`RunDetailPage` 在查询失败时 `data` 为 `undefined`，
  `TrajectoryPanel` 收到 `state=null` → 走合法空态分支，而非整页白屏（与 `CH:docs/54` §2 的空态语义一致）。

## 3. mock 说明

单个 `mockBackend(page, options)` 用 `page.route("**/api/**")` 拦截**所有** `/api` 请求，测试不触达真实后端/数据库/SessionClient：

- AppShell：`/api/workspaces`、`/api/ai/config`、`/api/health`、`/git`、`/tree`、`/conversations`、`/messages`、`/skills`、`/mcp`、`/worktrees`、`/index/jobs`；
- RunDetailPage：`/agent-runs/{id}`（详情）、`/agent-runs/{id}/diff`、`/agent-runs/{id}/tests`、`/projection/trajectory`（被测面，可按 `{kind:"json"}` 或 `{kind:"error"}` 注入 500）；
- PrPanel：`/agent-runs/{id}/pr-draft`、`/agent-runs/{id}/checks`；
- 兜底：未知端点返回 `{}`，保证请求不挂起、不触达真实后端。

**踩坑记录（值得后来者注意）**：全局 `CommandPalette` 会拉取当前 workspace 的 run 列表
（`GET /api/workspaces/{id}/agent-runs`）。若该端点被兜底成 `{}`（非数组），
`(runs.data ?? []).slice` 会抛 `TypeError`，React 把整棵组件树替换成错误边界输出 → 表现为「白屏 / 找不到面板」。
因此 `mockBackend` 显式对该端点返回 `[]`。这是 4 个用例首轮全部 `element(s) not found` 的根因，已修复。

## 4. 验证（原样命令、输出与 exit code）

> 本机 PATH 无 pnpm，使用 DSH 运行时自带 node/pnpm（`...\dependencies\node\bin\node.exe` + `...\dependencies\pnpm\bin\pnpm.mjs`），
> 等价于 `pnpm run typecheck` / `pnpm exec playwright test`。工作目录 `CH:frontend`。
> `[WebServer] ... NO_COLOR ...` 为 Vite/Playwright 子进程的环境变量告警，非错误。

### 命令 1：`pnpm run typecheck`

```text
$ tsc --noEmit
EXIT=0
```

### 命令 2：`pnpm exec playwright test e2e/harness-trajectory.spec.ts`

```text
Running 4 tests using 4 workers

  ok 3 [chromium] › e2e\harness-trajectory.spec.ts:315:3 › Harness v2 H5 TrajectoryPanel（全 mock） › 空态：projection 返回空 state 时显示「暂无事件」且无 console error (2.0s)
  ok 2 [chromium] › e2e\harness-trajectory.spec.ts:349:3 › Harness v2 H5 TrajectoryPanel（全 mock） › 失败态：failed + node error 文本可见 (2.1s)
  ok 1 [chromium] › e2e\harness-trajectory.spec.ts:363:3 › Harness v2 H5 TrajectoryPanel（全 mock） › 接口 500 降级：projection 500 时不白屏，run 内容仍渲染 (3.5s)
  ok 4 [chromium] › e2e\harness-trajectory.spec.ts:329:3 › Harness v2 H5 TrajectoryPanel（全 mock） › 终态：completed + 2 个节点渲染 status 徽章与 node 行 (21.1s)

  4 passed (24.7s)

EXIT=0
```

说明：终态用例在「4 worker 并发 + Vite dev 首次编译 lazy chunk」时会占到约 21s（单 worker 复跑为 2.0s），
属开发服务器冷编译开销，非用例逻辑耗时；仍在 `playwright.config.ts` 的 45s 超时内，稳定通过。
浏览器已就绪（`ms-playwright` 缓存含 `chromium-1248`），未触发 `playwright install`。

### 命令 3：`git status --short -- frontend`

```text
 M frontend/src/features/chat/AiPanel.tsx
 M frontend/src/features/runs/RunDetailPage.tsx
 M frontend/src/lib/api.ts
 M frontend/src/lib/types.ts
?? frontend/e2e/harness-trajectory.spec.ts
?? frontend/pnpm-lock.yaml
?? frontend/src/features/chat/seats/
?? frontend/src/features/runs/RunDetailPage.test.tsx
?? frontend/src/features/runs/TrajectoryPanel.test.tsx
?? frontend/src/features/runs/TrajectoryPanel.tsx
EXIT=0
```

说明：本刀独占的新增文件是 `frontend/e2e/harness-trajectory.spec.ts`。
其余 `M` / `??` 条目为**并行切片**（H5 seats、RunDetailPage 接入 projection、TrajectoryPanel、相关单测、
`pnpm-lock.yaml`）产生的改动，非本刀所为、本刀未触碰。

## 5. 明确未完成 / 边界（如实标注）

- **全 mock**：未做真后端联调 e2e；mock 只覆盖页面消费的响应形状，不能替代后端投影正确性测试（后者见 `CH:docs/44`）。
- **未做真实 SSE 断线重连模拟**：本刀不模拟 SSE 断线 / 重连 / 乱序。§6 的「断线重连」只模拟
  **HTTP projection 端点首次失败 + 客户端自动重试成功**（react-query `retry:1`），不涉及 SSE。
- **未做 SessionClient**：与任务书一致，SessionClient / follow 消费不在本刀范围。
- **不声称 H5 Phase 完成**：本刀只是 TrajectoryPanel + 断线/审批/证据 的 e2e 覆盖补齐。
- e2e 文件未纳入 `tsconfig.json`（其 `include` 仅 `src`），因此 `pnpm run typecheck` 不校验 `e2e/*.ts`；
  spec 的类型正确性由 Playwright 转译 + 实际运行保证（7 用例通过）。

## 6. 断线/审批刷新/证据恢复 e2e（H5 退出条件 #2）

本节在既有 `CH:frontend/e2e/harness-trajectory.spec.ts` 内**追加 3 个用例**（不新建文件、不改
`frontend/src/**` 产品代码），全部经 `page.route("**/api/**")` 全 mock，无真实后端依赖。

### 6.1 覆盖矩阵

| # | 用例 | mock 设计 | 核心断言（语义选择器） |
|---|---|---|---|
| 5 | 断线重连 | `projectionSequence: [503 error, completedProjection]`：第 1 次 projection 请求返回 **HTTP 503**，第 2 次（react-query `retry:1` 自动重试）返回 `completed`；`hits.projection` 计数 | 面板最终显示 `last_seq 9`、`node-implement` 行含 `completed`（从错误/空态恢复为正常渲染）；`hits.projection >= 2`；`collectErrors()` 为空（过滤静态资源噪声） |
| 6 | 审批刷新 | `runStatus:"waiting_approval"` + `runResult.approval_gate`；`runList` 含一条 `waiting_approval` run（`goal` 供 AttentionInbox 待审批列表）。`page.reload()` **前**把 mock 改为 `gate:"diff"`、`goal:"Approve the release plan"` | reload 前：审批卡「计划审批」+「批准计划」「拒绝」，AttentionInbox「待审批运行」列表项 `Approve the migration plan`；reload 后：审批卡变「diff 审批 · 批准后写入工作区」+「批准并应用」，列表项变 `Approve the release plan`；`hits.runDetail` 较刷新前增加 |
| 7 | 证据恢复 | `runResult.citations:[{path:"app.py",start_line:10,end_line:20,symbol_name:"main"}]`；Evidence 区由 `detail.result.citations` 驱动；`hits.runDetail` 计数 | 刷新前：`证据` 区 + `1 处引用` + `app.py:10-20` 可见；`page.reload()` 后同一 citation 仍渲染；`hits.runDetail >= 2`（route 命中计数证明重新请求）；`collectErrors()` 为空 |

设计要点：
- **断线重连**利用产品既有的 `main.tsx` `QueryClient({ queries: { retry: 1 } })`，无需改产品代码；
  `mockBackend` 新增 `projectionSequence` 按请求序号作答（越界固定取最后一项）。
- **审批刷新**用「刷新前后 mock 数据不同」的方式做**强断言**：若页面显示的是本地残留而非后端新数据，
  文案不会变化，用例即失败。审批卡取自 `RunDetailPage`（`detail.status === "waiting_approval"` 分支），
  审批列表取自 `AttentionInbox`（由 `/workspaces/{id}/agent-runs` 中 `status==="waiting_approval"` 派生）。
- **证据恢复**用 run 详情 `result.citations`（任务书允许「projection chat target 或 run result」），
  刷新后统计 `/agent-runs/{id}` 命中次数 ≥2，直接证明 Evidence 区来自新请求而非缓存残留。
- 三个用例均复用既有 `mockBackend` / `collectErrors` 辅助函数；`mockBackend` 仅**向后兼容地**扩展了
  `projectionSequence` / `runResult` / `runList` / `hits` 四个可选项，既有 4 个用例行为不变。

### 6.2 命令输出

> 环境同 §4：DSH 运行时自带 node/pnpm，工作目录 `CH:frontend`。`NO_COLOR` 告警为子进程环境变量提示，非错误。

命令 1：`pnpm run typecheck`

```text
$ tsc --noEmit

EXIT=0
```

命令 2：`pnpm exec playwright test e2e/harness-trajectory.spec.ts`

```text
Running 7 tests using 4 workers

  ok 1 [chromium] › e2e\harness-trajectory.spec.ts:390:3 › Harness v2 H5 TrajectoryPanel（全 mock） › 失败态：failed + node error 文本可见 (2.4s)
  ok 4 [chromium] › e2e\harness-trajectory.spec.ts:356:3 › Harness v2 H5 TrajectoryPanel（全 mock） › 空态：projection 返回空 state 时显示「暂无事件」且无 console error (2.6s)
  ok 3 [chromium] › e2e\harness-trajectory.spec.ts:404:3 › Harness v2 H5 TrajectoryPanel（全 mock） › 接口 500 降级：projection 500 时不白屏，run 内容仍渲染 (4.5s)
  ok 5 [chromium] › e2e\harness-trajectory.spec.ts:425:3 › Harness v2 H5 TrajectoryPanel（全 mock） › 断线重连：projection 首次 503、自动重试后恢复为正常渲染且无未捕获 console error (3.8s)
  ok 6 [chromium] › e2e\harness-trajectory.spec.ts:453:3 › Harness v2 H5 TrajectoryPanel（全 mock） › 审批刷新：page.reload() 后审批卡与待审批列表按后端 mock 新数据重建 (3.8s)
  ok 2 [chromium] › e2e\harness-trajectory.spec.ts:370:3 › Harness v2 H5 TrajectoryPanel（全 mock） › 终态：completed + 2 个节点渲染 status 徽章与 node 行 (8.0s)
  ok 7 [chromium] › e2e\harness-trajectory.spec.ts:517:3 › Harness v2 H5 TrajectoryPanel（全 mock） › 证据恢复：page.reload() 后 Evidence 区域重新请求并恢复 citations 渲染 (4.9s)

  7 passed (15.3s)

EXIT=0
```

命令 3：`git status --short -- frontend`（摘录，见 §6.3 说明）

```text
 M frontend/e2e/workbench.spec.ts
 M frontend/src/features/chat/AiPanel.tsx
 M frontend/src/features/runs/RunDetailPage.tsx
 M frontend/src/lib/api.ts
 M frontend/src/lib/types.ts
?? frontend/e2e/harness-trajectory.spec.ts
?? frontend/pnpm-lock.yaml
?? frontend/src/features/chat/seats/
?? frontend/src/features/runs/RunDetailPage.test.tsx
?? frontend/src/features/runs/TrajectoryPanel.test.tsx
?? frontend/src/features/runs/TrajectoryPanel.tsx
?? frontend/src/lib/sessionClient.test.ts
?? frontend/src/lib/sessionClient.ts
EXIT=0
```

### 6.3 边界说明

- 本轮**仅修改** `frontend/e2e/harness-trajectory.spec.ts`（追加 3 用例与向后兼容的 mock 扩展）
  和本文档；**未改** `frontend/src/**`、`playwright.config.ts`、`package.json`、后端、其它 docs。
- `git status` 中的 `M/??` 其它条目为**并行切片**（workbench、AiPanel、RunDetailPage、api/types、
  sessionClient、seats、pnpm-lock 等）产生，非本轮所为、本轮未触碰。

## 7. 自审

### 7.1 首刀（4 用例）
- **是否全 mock**：是。全部 `/api/**` 由 `page.route` 拦截并 `fulfill`，无真实后端/数据库依赖；命令 2 输出的 webServer 为本地 Vite dev。
- **是否与并行切片冲突**：否。未改 `TrajectoryPanel.tsx` / `RunDetailPage.tsx`（只读最新代码后按其现有 `data-testid` 与文案写断言）；
  并行切片若后续改动这些文件的 DOM，本 spec 仅依赖 `data-testid="trajectory-panel"`、空态文案与表头/徽章语义文本。
- **是否越界**：否。仅新建本 spec 文件 + 本文档；未改 `playwright.config.ts`、后端、受保护的 docs/25–62、README、index 等。

### 7.2 本轮 §6（H5 退出条件 #2，追加 3 用例）
- **是否全 mock**：是。3 个新用例全部经 `mockBackend` 的 `page.route("**/api/**")` 应答，断线重连的 503、
  审批 run 列表、evidence citations 均由 mock 提供，无真实后端/数据库/SessionClient。
- **是否只追加**：是。`frontend/e2e/harness-trajectory.spec.ts` 仅在既有 4 用例后追加 3 个；`mockBackend` 的改动
  全是**向后兼容的可选项**（`projectionSequence` / `runResult` / `runList` / `hits`），原 4 用例断言未变且仍通过。
- **是否改产品代码**：否。未改 `frontend/src/**`、`playwright.config.ts`、`package.json`、后端。
- **是否新建 doc**：否。只在既有 `docs/63` 追加 §6 与 §7.2，未新建任何文档、未改其它 docs / README / index。
- **是否声称 H5 Phase 完成**：否。仅补 #2 证据（断线重连/审批刷新/证据恢复），不声称 H5 Phase 完成；
  §5 已如实标注「非 SSE 断线、全 mock、非真后端联调」等边界。

---

## 原 docs/64 · Harness v2 · Browser SessionClient（eventWindow + cursor + generation + projectionBaseline）

> 范围：H2/H5 收口 —— 前端**纯状态机** `SessionClient`。只实现「帧 → 会话窗口状态」
> 的转换与不变量维护（baseline / replace / append / prepend / gap repair），
> **不接任何页面/组件、不接网络、不做 reconnect**。
>
> 依据：`docs/25` §6.3（Host/Client 边界）与 §9.3（版本与兼容性）；服务端帧契约以
> `backend/app/harness/sse_compat.py` 与 `backend/app/api/harness_events.py` 代码为准。
>
> 本切片**不声称 H2/H5 Phase 完成**：仅交付可单测的客户端窗口状态机；真实
> `follow`/`page` 网络接入、重连与 UI 消费属后续切片。

## 1. 目标与边界

### 1.1 目标

新建 `frontend/src/lib/sessionClient.ts`：一个**与 transport 解耦**的纯状态机类。

- 状态：`eventWindow: LedgerEventView[]`（按 `seq` 有序）、`cursor: string`
  （`"<generation>:<last_seq>"`）、`generation: number`、
  `projectionBaseline: unknown | null`、`gapPending: boolean`。
- 职责：baseline/replace、append、prepend、gap repair；组件只读 `window()` /
  `snapshot()` 的副本，不接触 raw event 或 transport（docs/25 §6.3）。

### 1.2 严格不做（本切片清单）

- **不 fetch、不 import `api.ts` / `sse.ts`**，不依赖 DOM / 计时器 / 随机数——纯逻辑。
- 不接页面/组件：`AiPanel` / `useChatSession` 等完全不动。
- 不改 `api.ts` / `sse.ts` / `store/*` / `useChatSession.ts`。
- 不改后端任何文件；不改 `vite.config.ts` / `package.json`。
- 不改 `docs/25`–`docs/63`、`README.md`、`docs/00-index.md`、`docs/06-multi-agent.md`。
- 不做真实网络 / reconnect（只做状态机）。

## 2. 服务端帧契约对齐

服务端（`sse_compat.py`）给出的两种帧：

```text
# follow 首帧（baseline_frame）
{ stream_id, generation, cursor, tail_page, projection_baseline, header? }

# follow 的 append 帧 / page 接口（page_frame）
{ stream_id, cursor, events, gap? }
```

`tail_page` / `events` 的每项都是 `to_event_item` 的 v1 条目形状：

```text
{ seq, event_id, type, supported: bool, event: str | null, data: object | null }
```

`SessionClient` 的 `toView` 把**两种来源**都收成统一的 `LedgerEventView`：

| 服务端字段 | `LedgerEventView` | 说明 |
|---|---|---|
| `seq` | `seq` | 必须是 `>=0` 整数，否则整条丢弃（不猜） |
| `event_id` | `event_id` | 非字符串回落 `""` |
| `type` | `type` | 非字符串回落 `""` |
| `payload` 或 `data` | `payload` | 优先 `payload`（ledger 形状），退化 `data`（v1 条目形状），都无则 `{}` |
| `model_visible`（若存在布尔） | `model_visible` | 仅服务端显式给布尔时透传 |

游标统一 `"<generation>:<seq>"`，与 `sse_compat.make_cursor` 同形；
`parseCursor` / `makeCursor` 一并导出，便于后续 transport 复用。

## 3. 状态机方法与不变量

### 3.1 方法表

| 方法 | 输入 | 行为 | 返回 |
|---|---|---|---|
| `applyBaseline(frame)` | baseline 帧（容错任意 `unknown`） | **新 generation（或首次 baseline）**：原子替换整个 `eventWindow`，整体替换 `projectionBaseline`（缺键即 `null`），清 `gapPending`；**同 generation**：按 `seq` 合并去重，`projectionBaseline` 仅在帧带该键时更新 | `{ generation, replaced }` |
| `applyAppend(frameOrEvents)` | `{events}` 帧 / `{tail_page}` 帧 / `LedgerEventView[]` | 只接受与窗口**严格连续**（期望 `last_seq+1`）的事件；跳号则置 `gapPending=true` 并**整批丢弃** | `{ gap, appended }` |
| `applyPrepend(events)` | 历史页事件数组 / 帧 | 向窗口前插入更早历史，按 `seq` 有序去重（重复保留窗口内已有版本），不移动 `cursor` | `{ prepended }` |
| `needsGapRepair()` | — | 是否待修复 | `boolean` |
| `clearGap()` | — | 清 gap 标记 | `void` |
| `mergeProjectionBaseline(p)` | 投影 `state` | 合并/替换投影基线（深拷贝） | `void` |
| `window()` | — | 窗口副本（元素 `payload` 深拷贝） | `LedgerEventView[]` |
| `snapshot()` | — | 全量状态副本 | `SessionSnapshot` |

### 3.2 不变量

1. `eventWindow` 始终按 `seq` **严格升序**且**无重复**。
2. `cursor === "<generation>:<head_seq>"`，`head_seq` 为窗口末条 `seq`（空窗口为 0）；
   帧内 `cursor` 仅在与当前 generation 一致且 `seq >= 末条 seq` 时被采用。
3. `gapPending=true` 时窗口保持「最后一次可信内容」不变；**跳号批次整体丢弃**，
   绝不半截拼入（不是「静默拼错」，也不是「部分追加」）。
4. 只有 `applyBaseline` 会切换 `generation`；换 generation 一定原子替换窗口与投影基线。
5. `window()` / `snapshot()` 返回深拷贝副本，外部改动不影响内部状态。

### 3.3 gap 语义（为什么真能防污染）

append 时用 `expected = last_seq + 1` 做**顺序校验**：

- 批内每条 `seq === expected` 才收；遇到 `seq !== expected` 立即
  `gapPending = true` 并 `return { gap: true, appended: 0 }`——**在写窗口之前返回**，
  因此被测批次一条也不落地，不会产生乱序/重复/断段。
- 修复路径：调用方用 `page(after_seq=cursor)` 取回连续缺段 → `clearGap()` →
  `applyAppend` 连续事件即恢复（测试用例覆盖）。
- 重复事件（`seq <= 窗口末条`）自动跳过，保证幂等重放不膨胀窗口。

## 4. 验证（原样输出）

### 命令 1：`pnpm run typecheck`

```text
$ tsc --noEmit
[exit code: 0]
```

### 命令 2：`pnpm test`（全量，既有 109 + 新增 15 = 124）

```text
$ vitest run

 RUN  v5.1.0 D:/Develop/Code project/agent_develop/CodeHive/frontend

 ✓ src/features/chat/ContextBreakdown.test.tsx (5 tests) 310ms
 ✓ src/components/ui/Markdown.test.tsx (3 tests) 263ms
 ✓ src/components/ui/PaneHeader.test.tsx (3 tests) 488ms
 ✓ src/features/chat/seats/SessionTabsSeat.test.tsx (2 tests) 473ms
   ✓ SessionTabsSeat (2)
     ✓ 渲染标签页，切换 / 关闭 / 新建全部走 props 回调 459ms
 ✓ src/features/chat/seats/HistorySeat.test.tsx (2 tests) 660ms
   ✓ HistorySeat (2)
     ✓ 渲染会话列表，搜索 / 切换 / 归档 / 加载更多全部走 props 回调 649ms
 ✓ src/features/chat/TurnContext.test.tsx (4 tests) 527ms
   ✓ PlanStrip (1)
     ✓ shows progress and expands the full checklist 443ms
 ✓ src/features/chat/seats/StatusSeat.test.tsx (1 test) 297ms
 ✓ src/components/layout/WorkspaceSwitcher.test.tsx (2 tests) 658ms
   ✓ WorkspaceSwitcher (2)
     ✓ shows the environment and switches workspaces 536ms
 ✓ src/components/layout/BottomPanel.test.tsx (4 tests) 1145ms
   ✓ BottomPanel terminal (4)
     ✓ opens a local terminal with the default shell banner 436ms
     ✓ runs a command and renders its output 348ms
 ✓ src/components/ui/Modal.test.tsx (3 tests) 394ms
   ✓ Modal (3)
     ✓ renders the title, description and children when open 348ms
 ✓ src/features/chat/seats/ComposerSeat.test.tsx (3 tests) 611ms
   ✓ ComposerSeat (3)
     ✓ 渲染排队消息，移除走 removeQueued 回调 362ms
 ✓ src/features/chat/ApprovalModeControl.test.tsx (3 tests) 1100ms
   ✓ ApprovalModeControl (3)
     ✓ switches to the other modes immediately 440ms
     ✓ enables full access after confirmation 359ms
 ✓ src/features/runs/RunDetailPage.test.tsx (12 tests) 242ms
 ✓ src/components/layout/ScmView.test.tsx (5 tests) 450ms
 ✓ src/features/settings/MemorySection.test.tsx (3 tests) 1055ms
   ✓ MemorySection (3)
     ✓ runs memory reflection 322ms
     ✓ reloads with the debounced query 545ms
 ✓ src/features/runs/TrajectoryPanel.test.tsx (7 tests) 167ms
 ✓ src/lib/utils.test.ts (6 tests) 18ms
 ✓ src/features/runs/SpecGraph.test.tsx (2 tests) 144ms
 ✓ src/lib/sse.test.ts (7 tests) 20ms
 ✓ src/lib/sessionClient.test.ts (15 tests) 23ms
 ✓ src/store/typeScale.test.ts (4 tests) 13ms
 ✓ src/features/chat/seats/MessageListSeat.test.tsx (1 test) 101ms
 ✓ src/lib/shortcuts.test.ts (7 tests) 13ms
 ✓ src/store/presentation.test.ts (2 tests) 10ms
 ✓ src/features/chat/chatQueue.test.ts (3 tests) 8ms
 ✓ src/store/chatInteractions.test.ts (2 tests) 8ms
 ✓ src/store/diffComments.test.ts (2 tests) 8ms
 ✓ src/features/chat/conversationBridge.test.ts (1 test) 6ms
 ✓ src/features/chat/chatSuggestions.test.ts (4 tests) 8ms
 ✓ src/store/sendBehavior.test.ts (2 tests) 4ms
 ✓ src/store/diff.test.ts (2 tests) 3ms
 ✓ src/components/code/FileTree.test.ts (2 tests) 3ms

 Test Files  32 passed (32)
      Tests  124 passed (124)
   Start at  02:02:12
   Duration  8.35s (environment 61%, setup 18%, tests 10%, import 7%, transform 3%, worker 1%)
[exit code: 0]
```

### 命令 3：`git status --short -- frontend`

```text
 M frontend/src/features/chat/AiPanel.tsx
 M frontend/src/features/runs/RunDetailPage.tsx
 M frontend/src/lib/api.ts
 M frontend/src/lib/types.ts
?? frontend/e2e/harness-trajectory.spec.ts
?? frontend/pnpm-lock.yaml
?? frontend/src/features/chat/seats/
?? frontend/src/features/runs/RunDetailPage.test.tsx
?? frontend/src/features/runs/TrajectoryPanel.test.tsx
?? frontend/src/features/runs/TrajectoryPanel.tsx
?? frontend/src/lib/sessionClient.test.ts
?? frontend/src/lib/sessionClient.ts
[exit code: 0]
```

### 汇总行

- 命令 1 `pnpm run typecheck`：**PASS**，`[exit code: 0]`。
- 命令 2 `pnpm test`：**PASS**，`Test Files 32 passed (32)` / `Tests 124 passed (124)`，
  `[exit code: 0]`（既有 109 + 新增 `sessionClient` 15 = 124）。
- 命令 3 `git status --short -- frontend`：`[exit code: 0]`；本切片只新增
  `frontend/src/lib/sessionClient.ts` 与 `frontend/src/lib/sessionClient.test.ts`
  两个 `??` 文件；其余 `M`/`??` 均为该工作区既有改动，本切片未触碰。

## 5. 自审

1. **gap 语义是否真防污染**：是。`applyAppend` 在 `seq !== expected` 时先置
   `gapPending` 再 `return`，窗口赋值发生在其后——跳号批次零落地。测试
   「跳号：整批丢弃、窗口不被污染」与「批内跳号也整批丢弃」两例断言窗口
   `seq` 与 cursor 均不变；「clearGap 后重新 append 连续事件即恢复」验证修复闭环。
2. **是否纯逻辑无 IO**：是。`sessionClient.ts` 无 `fetch`、无 `api`/`sse` 导入、
   无 DOM/计时器/随机数；只做纯数据转换，Vitest 可在 jsdom 下直接跑。
3. **是否越界**：否。仅新增两个前端文件 + 本文件 `docs/64`；未改页面/组件、
   未改 `api.ts`/`sse.ts`/`store/*`、未改后端、未改配置、未动 `docs/25`–`63`。
   未声称 H2/H5 Phase 完成。

---

## 原 docs/65 · Harness v2 · messages writer 正式切换（§9.3 feature flag 共存，默认关闭）

> 范围：H2 收口 6。按 docs/25 §9.3「API v1/v2 通过 feature flag 共存」的要求，新增一个
> **settings 开关** `chat_ledger_projection_writer`，把 messages 的写入路径从「persist
> 直插」安全地切换为「ledger 投影（`MessageProjector.project`）写入」，**默认关闭**（生产
> 仍走既有 persist writer）。
>
> 依据：docs/25 §9.2 / §9.3、docs/62（`MessageProjector` 与 persist writer 的等价性已证）。
>
> **不声称 H2 Phase 完成**：默认仍是 v1 writer，本刀只提供可回退的迁移开关。

## 1. 目标与 lead 裁决

lead 裁决（binding）：

1. `settings` 增加 `chat_ledger_projection_writer: bool = False`（只加字段，不改现有字段）；
2. `persist._save_assistant` 加分支：`False`（默认）逐行行为不变；`True` 不直接插
   Message 行，改由 ledger 投影生成 messages 行，并返回与原来同类型/同字段的
   `Message`（供上游 `message.id` 使用）；
3. `ledger_hook.record_turn_safely` 在 True 模式下不得与 persist 双写同一批事件——
   事件写入职责收敛到一处。

## 2. 开关语义与「双写互斥」方案

| 模式 | 谁写 `messages`（assistant 行） | 谁写 ledger 事件 |
| --- | --- | --- |
| `False`（默认，生产） | `persist._save_assistant` 直插 `Message` | 调用点 `answer.py` / `stream.py` 的 `record_turn_safely(commit=True)` |
| `True` | `MessageProjector.project`（由 `persist._save_assistant` 调用） | `persist._save_assistant` 内部 `record_turn_safely(commit=False)` |

**核心不变量：同一字段只有一个 writer，且绝不同时写。** 具体做法：

1. `True` 模式下，`persist._save_assistant` 不再 `db.add(Message(...))` assistant 行，
   而是先以 `record_turn_safely(commit=False)` 在本事务内写 2 条 session 事件
   （`user/message` / `assistant/message`），再 `MessageProjector.project` 从 ledger
   重放，**只由 projector 完成那一次 INSERT**。
2. 调用点（`answer.py:119` / `stream.py:337`）在 `_save_assistant` 之后仍会调用
   `record_turn_safely(commit=True)`。为避免同一轮被写第二遍（`seq` 前移 → 双写），
   `ledger_hook.record_turn_safely` 在 **True 且 `commit=True`** 时**直接让位**
   （`return False`，不写事件）——事件写入职责因此收敛到 `persist`（`commit=False`
   分支）。这是本刀对 `ledger_hook` 的唯一改动，属 §6 允许的「为互斥必需」并在此说明；
   默认 `False` 不进入该分支，行为逐行不变。

**用户消息由谁写？** 仍由 `prepare_chat` 在提问时独立 `commit`（未改 `prepare.py`）。
投影按「同 conversation 下 `(created_at, id)` 位置」对齐（docs/62 §3），已存在的用户行
落 `matched`（只覆盖 role/content，内容一致），assistant 行落 `created`，总行数恒等于
预期轮次消息数。因此不存在「同一条逻辑消息被写两遍」。

## 3. 实现细节

### 3.1 `config.py`
新增字段（`Settings`）：

```python
chat_ledger_projection_writer: bool = False
```

### 3.2 `persist.py`

- `_save_assistant`：函数入口加 `if settings.chat_ledger_projection_writer:` 分支；
  `False` 时**保持原实现逐行不变**（直插 + 更新会话 + commit + refresh）。
- `_save_assistant_via_projection(...)`（True 专用，返回 `Message | None`）：
  1. 取 `conversation.workspace_id`（`_save_assistant` 签名无 workspace_id，从会话读）；
  2. 取该会话**最后一条 user 消息**作为本轮问题文本（`prepare_chat` 已落库；编辑/重生成
     场景下即为被编辑后内容），无用户消息则返回 `None` 落回默认直插；
  3. `record_turn_safely(commit=False)` 写 2 条事件（若尚未写）；
  4. `MessageProjector.project(conversation_id, created_at=user_row.created_at)` ——
     以**用户行的 `created_at`（DB 时钟）**为投影基准时间，避免应用时钟与 DB 时钟偏差
     导致新建行排序错乱；
  5. 回读 assistant 行，在同一事务内补齐事件 payload 不携带的展示字段
     （`citations / steps / todos / changed_files / tokens_in / tokens_out`），使 True
     模式与默认 writer 的字段一致；仍是 projector 的**一次** INSERT，不是双写；
  6. `commit` + `refresh`，返回该行（供上游 `message.id`）。
- 兜底：若投影路径不可用（缺用户消息 / ledger 写入失败），`_save_assistant_via_projection`
  返回 `None`，`_save_assistant` 落回**默认直插**，保证消息不丢；这仍是单一写入。

### 3.3 `ledger_hook.py`
`record_turn_safely` 顶部新增让位分支（见 §2 第 2 点）：

```python
if settings.chat_ledger_projection_writer and commit:
    return False
```

不改 `commit` 参数本身的语义（`commit=False` 依旧只 flush 不提交、事务由调用方控制），
也不改 SAVEPOINT / 幂等 / 异常消化逻辑；默认模式下完全不变。

## 4. 验证（真实 Postgres，原样输出）

命令 1（本刀用例）：

```text
$ uv run pytest -o addopts="" -rs tests/test_harness_v2_writer_switch.py
============================= test session starts =============================
platform win32 -- Python 3.12.15, pytest-9.2.0, pluggy-1.7.0
rootdir: D:\Develop\Code project\agent_develop\CodeHive\backend
configfile: pyproject.toml
plugins: anyio-4.15.1, asyncio-1.4.1, cov-7.1.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=function, asyncio_default_test_loop_scope=function
collected 4 items

tests\test_harness_v2_writer_switch.py ....                              [100%]

============================== 4 passed in 1.01s ==============================
EXIT=0
```

命令 2（回归：本刀 + chat 契约/流 + 投影 + ledger hook）：

```text
$ uv run pytest -o addopts="" -rs tests/test_harness_v2_writer_switch.py tests/test_chat_contract.py tests/test_chat_stream.py tests/test_harness_v2_messages_projection.py tests/test_harness_v2_chat_ledger_hook.py
============================= test session starts =============================
platform win32 -- Python 3.12.15, pytest-9.2.0, pluggy-1.7.0
rootdir: D:\Develop\Code project\agent_develop\CodeHive\backend
configfile: pyproject.toml
plugins: anyio-4.15.1, asyncio-1.4.1, cov-7.1.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=function, asyncio_default_test_loop_scope=function
collected 27 items

tests\test_harness_v2_writer_switch.py ....                              [ 14%]
tests\test_chat_contract.py ......                                       [ 37%]
tests\test_chat_stream.py ....                                           [ 51%]
tests\test_harness_v2_messages_projection.py ......                      [ 74%]
tests\test_harness_v2_chat_ledger_hook.py .......                        [100%]

============================== 27 passed in 4.00s ==============================
EXIT=0
```

命令 3（ruff）：

```text
$ uv run ruff check app/core/config.py app/services/chat/persist.py tests/test_harness_v2_writer_switch.py
All checks passed!
EXIT=0
```

命令 4（`git status --short`）：见 §6（`config.py` / `persist.py` 在变更列表；本刀新增测试
与本文档为 `??`）。工作区另有其它子代理的既有改动（如 `answer.py` / `stream.py` /
`prepare.py` 等），**非本刀所改**，按环境约束未清理。

补充自检（非交付命令）：`tests/test_harness_v2_sse_ingest.py -k messages_writers` →
`1 passed`。本刀未新增任何 `Message(` 写点（`persist.py` 本就在白名单内，投影插入仍由
`harness/messages_projection.py` 承担），「messages 写入点 = 显式白名单」不变量保持通过。

### 4.1 四条测试要求对应关系

1. **默认 False 行为不变**：`test_default_false_writer_unchanged` —— 一轮写入恰好 2 行
   （user + assistant）、字段/顺序与切换前一致，且 `_save_assistant` 自身不写 ledger；
   `test_chat_contract.py` 全绿。
2. **True 走投影、无重复行**：`test_true_projects_without_duplicate_rows` —— 行数 == 2
   （双写互斥的直接证据：若双写会是 3/4 行），ledger 事件 seq `[1,2]`、type/text 正确，
   `reconcile` 三项差异全空。
3. **True 下 `message.id` 可用**：`test_true_sse_persisted_has_message_id` —— 真实
   `stream_answer`（stub LLM），SSE `persisted` 事件的 `message_id` 能回读到真实 assistant
   行，且本会话恰好 2 行。
4. **开关切换不损坏历史**：`test_toggle_does_not_corrupt_history` —— 默认跑第一轮、
   切 True 跑第二轮，4 行顺序为 问题1/回答1/问题2/回答2，ledger 恰好 4 条（无重复），
   `reconcile` 零差异。

## 5. 边界与明确不做

- **默认仍 v1 writer**：`chat_ledger_projection_writer` 默认 `False`，生产路径行为零变化。
  本刀不声称 H2 Phase 完成，开关仅为迁移准备、可随时回退。
- True 模式下 assistant 行的 `citations / steps / todos / changed_files / tokens` 由
  `_save_assistant_via_projection` 在投影生成后**同事务补齐**（因为 `chat_turn_events`
  payload 目前只含 `{"text": ...}`）。即「实体 INSERT 由 projector 单写、展示字段由
  persist 补齐」，不是双写；若将来事件 payload 扩展携带这些字段，可改为纯投影。
- True 模式下 ledger 事件的 `question` 文本取自「最后一条 user 消息内容」。对普通问答与
  编辑/重生成与 `prepare_chat` 一致；对 `/skill` 等经 `parse_skill_command` 变换的提问，
  事件文本为原始用户输入而非解析后 `prepared.question`（messages 行内容不受影响）。
  事件 `snapshot_id` 在 True 路径为 `None`（`_save_assistant` 不持有 index_job_id），
  不影响 role+content 等价性。
- 未改：`messages_projection.py`、`chat_ledger.py`、`chat_turn_events` payload、
  `models/*`、`alembic/*`、`api/*`、`agents/*`、`prepare.py`、前端、`conftest.py`、
  `pyproject.toml`、`docs/25`–`64`、`README.md`、`docs/00-index.md`、
  `docs/06-multi-agent.md`。
- 未删除任何现有 persist 逻辑（默认路径完整保留）。

## 6. 文件清单

- 改 `backend/app/core/config.py`：+1 字段 `chat_ledger_projection_writer: bool = False`。
- 改 `backend/app/services/chat/persist.py`：`_save_assistant` 加 flag 分支（默认路径零
  变化）+ 新增 `_save_assistant_via_projection`。
- 改 `backend/app/services/chat/ledger_hook.py`：`record_turn_safely` 在 True 且
  `commit=True` 时让位（互斥必需，见 §2）。
- 新建 `backend/tests/test_harness_v2_writer_switch.py`：4 个真实 PG 用例。
- 新建本文档 `docs/65-harness-v2-messages-writer-switch.md`。

`git status --short` 中本刀相关项：

```text
 M backend/app/core/config.py
 M backend/app/services/chat/persist.py
?? backend/tests/test_harness_v2_writer_switch.py
?? docs/65-harness-v2-messages-writer-switch.md
```

（`ledger_hook.py` 在基线里尚未纳入 Git 跟踪，故整目录/该文件显示在既有 `??` 集合内，非本
刀新增文件；本刀对它的改动为上述让位分支。）

## 7. 自审

- **默认路径是否零变化？** 是。`_save_assistant` 仅在 `settings.chat_ledger_projection_writer`
  为真时走新分支；`ledger_hook` 仅在 True 且 `commit=True` 时让位。默认 `False`
  下两处均不进新分支，`test_default_false_writer_unchanged` 与
  `test_chat_contract.py` / `test_chat_stream.py` 回归全绿佐证。
- **双写是否用行数证明互斥？** 是。True 用例断言 messages 行数恰为 2（单轮）/4（双轮），
  并断言 ledger 事件恰为 2/4 条；若发生双写，行数或事件数会翻倍而断言失败。`reconcile`
  另证投影与现表零差异。
- **是否越界？** 未越界：仅触碰 config / persist / ledger_hook（互斥必需，§2 说明）+
  测试 + 本文档；`prepare.py`、`answer.py`、`stream.py`、`messages_projection.py` 等禁止
  或非交付范围文件均未改动（工作区中它们的 `M/??` 为其它子代理既有改动，非本刀）。

---

## 原 docs/66 · Harness v2 H4 收口：node_runner 真实 provider 适配层（占位骨架）

> 状态：实现子代理交付。**不声称 H4 Phase 完成**——本切片交付的是「A/B/C 三类图可编译并跑通的 provider 骨架」，真实 handler（LLM / 工具 / 沙箱）属后续切片。
>
> 上游依据：`docs/25` §5（Typed Graph：node role / NodeResult 交接 / bounded loop）、§7.1（Capability Registry，provider 注入）、§11.1 I3/I8（NodeResult schema 校验；子 Agent 不能提权）。

## 1. 背景与目标

`RunEngineCore` 通过 Driver Port 注入 `node_runner: Callable[[AgentNode, dict], Awaitable[NodeResult]]`，但此前只有测试里的**假实现**。本切片补齐「真实可注入的 provider 注册表 + node_runner 工厂」：把 `AgentNode.role` 映射到具体执行函数（provider handler），使 `RunEngineCore` 能拿到按角色分发的真实 `node_runner`。

**边界（明确不做）**：不接真实 LLM / 工具 / 沙箱（默认 handler 为占位实现）；不改 `run_engine.py` / `graph_compiler.py` / `presets.py` / `assembly.py` / `contracts.py`；不改 orchestrator 主链路；不重跑 benchmark。

## 2. 交付物

| 文件 | 说明 |
|---|---|
| `backend/app/harness/node_providers.py` | 新增。provider 注册表 + `node_runner` 工厂 + 默认占位注册表 + `run_graph_with_providers` 便捷入口。 |
| `backend/tests/test_harness_v2_node_providers.py` | 新增。纯本地测试（无 DB / 无网络），12 个用例。 |
| `docs/66-harness-v2-node-providers.md` | 本文档。 |

## 3. 设计

### 3.1 `NodeProviderSpec`（frozen dataclass）

```python
@dataclass(frozen=True)
class NodeProviderSpec:
    role: str
    input_schema: str
    output_schema: str
    handler: Callable[[AgentNode, dict], Awaitable[dict]]
    requires_evidence: bool
```

`frozen` 保证注册后 handler 无法通过 spec 篡改 role / handler（I8 结构前提之一）。

### 3.2 `NodeProviderRegistry`（fail-closed）

- `register(spec)`：重复 `role` 抛 `ValueError`（不覆盖）；
- `resolve(role)`：无 provider → `NodeProviderUnavailableError`（fail-closed，绝不静默退化到默认实现）；
- `roles()`：按注册序返回 role 元组（确定性）。

### 3.3 `build_node_runner(registry, *, policy_id, run_id, schema_validator=None)`

按 `node.role` 解析 handler 并调用，产出 `NodeResult`：

1. **provider 缺失** → 返回 `NodeStatus.FAILED`（`error.kind = "provider_unavailable"`），不抛；
2. **handler 抛异常** → 返回 `NodeStatus.FAILED`（`error = {"message": str(exc), "type": type(exc).__name__}`），不抛；
3. **输出不符合 `node.output_schema`** → 返回 `NodeStatus.FAILED`（`error.kind = "schema_invalid"`）。校验用可注入的 `schema_validator(schema_name, output) -> bool`，默认「必须 dict 且非空」；
4. **成功** → 组装 `NodeResult(status=COMPLETED, instance_id=f"{run_id}:{node_id}@1", citations/evidence_pack_ids/usage 从 output 拆出, started/finished now, policy_id, run_id)`，并强制 `NodeResult.model_validate(...)` 往返通过。

### 3.4 `default_in_memory_registry()`

注册 planner / coder / tester / reviewer / coordinator **五个占位 role**。占位 handler 返回固定结构：

```python
{"summary": f"{role} placeholder completed",
 "result": {"role": role, "node_id": node.node_id, "upstream": [...]}}
```

供测试与「A/B/C 三类图可运行」证明；不接真实 LLM / 工具。

### 3.5 `run_graph_with_providers(graph, *, run_id, workspace_id, snapshot_id, policy_id, registry=None)`

内部 `RunEngineCore(graph, node_runner=build_node_runner(...)).run(...)`，返回 `RunSettlement`。`registry` 缺省为 `default_in_memory_registry()`。

## 4. 验证（原样输出与 exit code）

工作目录 `backend/`，前置 `$env:UV_CACHE_DIR = Join-Path $env:TEMP 'codehive-r71-noderunner-uv-cache'`。

### 命令 1：新增测试

```text
$ uv run pytest -o addopts="" -rs tests/test_harness_v2_node_providers.py
============================= test session starts =============================
platform win32 -- Python 3.12.15, pytest-9.2.0, pluggy-1.7.0
rootdir: D:\Develop\Code project\agent_develop\CodeHive\backend
configfile: pyproject.toml
plugins: anyio-4.15.1, asyncio-1.4.1, cov-7.1.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=function, asyncio_default_test_loop_scope=function
collected 12 items

tests\test_harness_v2_node_providers.py ............                     [100%]

============================= 12 passed in 0.58s ==============================
```

exit code：`0`

### 命令 2：回归（node_providers + run_engine + presets）

```text
$ uv run pytest -o addopts="" -rs tests/test_harness_v2_node_providers.py tests/test_harness_v2_run_engine.py tests/test_harness_v2_presets.py
============================= test session starts =============================
platform win32 -- Python 3.12.15, pytest-9.2.0, pluggy-1.7.0
rootdir: D:\Develop\Code project\agent_develop\CodeHive\backend
configfile: pyproject.toml
plugins: anyio-4.15.1, asyncio-1.4.1, cov-7.1.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=function, asyncio_default_test_loop_scope=function
collected 63 items

tests\test_harness_v2_node_providers.py ............                     [ 19%]
tests\test_harness_v2_run_engine.py .............                        [ 39%]
tests\test_harness_v2_presets.py ......................................  [100%]

============================= 63 passed in 0.33s ==============================
```

exit code：`0`

### 命令 3：ruff

```text
$ uv run ruff check app/harness/node_providers.py tests/test_harness_v2_node_providers.py
All checks passed!
```

exit code：`0`

### 命令 4：`git status --short`

```text
$ git status --short
```

输出为仓库既有的大量未跟踪 / 已修改条目（本切片之前即存在的 H0–H5 工作）。与本切片相关的两条是（`backend/app/harness/` 整体为未跟踪目录，故按目录行显示，`node_providers.py` 在其中）：

```text
?? backend/app/harness/
?? backend/tests/test_harness_v2_node_providers.py
```

以及新增文档 `?? docs/66-harness-v2-node-providers.md`（创建后再执行 `git status --short` 会追加该行）。

exit code：`0`（本切片未产生任何 git 写操作；仓库脏状态是既有工作区状态，非本切片造成）。

## 5. A/B/C 三类图跑通证据

均通过 `run_graph_with_providers` + `default_in_memory_registry()` 跑通（见测试 5/6/7）：

| 类 | preset | 图（编译后拓扑序） | 结算 | 节点数 |
|---|---|---|---|---|
| A | `single` | `coder` | `completed` | 1 |
| B | `fixed` | `planner → coder/tester → reviewer` | `completed` | 4 |
| C | `supervisor` | `supervisor(coordinator) → worker(coder) → reviewer` | `completed` | 3 |

- A（单 coder 直出）：`settlement.status == "completed"`，`node_results` 为 `["coder"]`；
- B（planner/coder/tester/reviewer）：`settlement.status == "completed"`，`len(node_results) == 4`，顺序 `planner, coder, tester, reviewer`；
- C（coordinator 委派占位 worker，经 reviewer 汇总）：`settlement.status == "completed"`，`node_results` 为 `["supervisor", "worker", "reviewer"]`。

> C 类用的是 `presets.supervisor`（而不是 `dynamic`）。`dynamic` 是 v2 占位映射（受限 DSL 属 H6），本骨架不声称其「动态 fanout」已实现；`supervisor` 的固定三节点图已足以证明「coordinator 角色可分发执行」。

## 6. role → provider 映射表（默认占位注册表）

| role | input_schema | output_schema | requires_evidence | handler（占位） |
|---|---|---|---|---|
| `planner` | `TurnInput` | `TurnOutput` | False | 固定 `{"summary","result"}` |
| `coder` | `TurnInput` | `TurnOutput` | True | 固定 `{"summary","result"}` |
| `tester` | `TurnInput` | `TurnOutput` | True | 固定 `{"summary","result"}` |
| `reviewer` | `TurnInput` | `TurnOutput` | True | 固定 `{"summary","result"}` |
| `coordinator` | `TurnInput` | `TurnOutput` | False | 固定 `{"summary","result"}` |

未注册 role（如 `retriever` / `summarizer` / `human_gate` / `applier`）→ `resolve` fail-closed，节点结算为 `FAILED`（`provider_unavailable`），Run 结算 `failed`，不抛。

## 7. 自审

### 7.1 fail-closed

- `NodeProviderRegistry.resolve` 对未知 role 抛 `NodeProviderUnavailableError`，无「默认回退」路径；
- `build_node_runner` 捕获该异常并返回 `FAILED`，Run 结算 `failed`（测试 8：`error.kind == "provider_unavailable"`，`settlement.status == "failed"`，无异常外泄）；
- 输出非 dict / 空 / 缺必需键 / handler 异常 / `NodeResult` 契约不合，全部转成 `FAILED`，不向引擎抛出（测试 3/4）。

### 7.2 I8 结构性保证（子 Agent 不能提权）

- handler 的调用参数严格为 `(node, inputs)`：runner 从不把 `registry` 或任何注册 / 变更接口传给 handler（测试 10 断言 `argc == 2`，且 node/inputs 为同一对象）；
- `NodeProviderSpec` 为 `frozen`，handler 无法经 spec 篡改 role / handler（测试 10 断言赋值抛 `FrozenInstanceError`）；
- 这是**结构性隔离**（参数面 / 数据面），不是运行时沙箱；真正的权限边界由后续 ToolPipeline / ExecutionPolicy 切片承担。`build_node_runner` docstring 已写明该保证。

### 7.3 是否越界

- 仅新增 3 个文件（2 个代码/测试 + 本 doc）；**未修改** `run_engine.py`、`graph_compiler.py`、`presets.py`、`assembly.py`、`contracts.py`、`models/*`、`alembic/*`、`services/*`、`api/*`、`agents/*`、前端、`conftest.py`、`pyproject.toml`、`docs/25`–`65`、`README.md`、`docs/00-index.md`、`docs/06-multi-agent.md`；
- 未接真实 LLM / 工具 / 沙箱，未改 orchestrator 主链路，未重跑 benchmark；
- 无 git 写操作、无删除既有文件、无清理工作区。

## 8. 明确未做（后续切片）

- **真实 handler**：LLM 调用、工具调用、证据包装配、沙箱执行均未接；
- **真实 schema 注册表**：`schema_validator` 默认只做「dict 且非空」浅校验；Typed Edge 深层 schema / 必需键注册表属后续；
- **`dynamic` 受限 DSL**：按 `docs/25` §12 属 H6；
- **H4 Phase 完成声明**：本切片仅「A/B/C 三类图可编译并跑通的 provider 骨架已就位」，真实 handler 属后续。
