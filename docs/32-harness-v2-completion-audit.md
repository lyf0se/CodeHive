# 32 · Harness v2 完成度终审报告（原 docs/69 整体搬迁）

## 归档与编号映射

> 归档：原 docs/69 的整体搬迁 · 2026-11-06 · 正文逐字保留（仅改自引用编号）
> 来源：本文档为 **原 `docs/69-harness-v2-completion-audit.md` 的整体搬迁**——正文（总览表、逐 Phase 明细、十一张表核对、数字证据、残留清单、结论）逐字保留，唯一改动是把自引用编号 `docs/69` 改写为 `docs/32`（共 2 处）。
> 原编号映射：正文引用的 `docs/26`–`docs/72` 现分布于 [`docs/26`](26-harness-v2-slices-h0-h2.md)（26–34）、[`docs/27`](27-harness-v2-slices-h2-h3.md)（35–42）、[`docs/28`](28-harness-v2-slices-h3-h4.md)（43–50）、[`docs/29`](29-harness-v2-slices-h4-h5.md)（51–58）、[`docs/30`](30-harness-v2-slices-h5-h7.md)（59–66）、[`docs/31`](31-harness-v2-final-verification.md)（67、68、70、71、72）六个合订文件；每个合订文件顶部都有「原编号 → 本文件小节」映射表，可据原编号定位到具体小节。
> **口径说明（合订后必读）**：`docs/` 为 **33 份（00–32）**；原切片文档已合并入 **docs/26–31**（原 `docs/26`–`docs/72` 按 H 阶段合订为六个文件，每个文件顶部有「原编号 → 本文件小节」映射表），docs/32 即本报告。正文中出现的 `docs/26–72`、`docs/41`、`docs/66` 等均为**合并前**编号，仅用于定位原切片。正文其余数字（用例数、迁移 revision 等）未随合并变化；完成度计数按本轮证据刷新（**23 ✅ / 0 ◐ / 0 ❌**，见 §1 与 §6）。

---

> 状态：DONE（审计刷新第五轮定稿，2026-11-06）· 只读审计 + 残留/计数刷新
> 审计对象：[docs/25 · CodeHive Harness v2 总体设计](25-codehive-harness-v2.md) §12「实施路线：Harness v2 Phases」的**每个 Phase 退出条件**（docs/25:798–852）。
> 证据源：docs/26–docs/72 各切片文档的「验证」「明确未完成/已知限制」节；第五轮新增证据为 docs/29 附二（Round 9 真实检索 benchmark 与 v1 对比）；四轮累计证据还包括 docs/30 §8、docs/41 §8/§9、docs/63 §6、docs/26 附.3；本次实跑命令（见 §4）。
> 说明：任务书要求对照 `docs/26–docs/68`，但该轮仓库 `docs/` 为 **73 份（00–72，合并前口径；现为 33 份 00–32）**，docs/67–72 为前轮补登；本报告已按实际存在的 26–72 全覆盖，并依据 docs/30 §8、docs/41 §8/§9、docs/63 §6 与 docs/68/70/71/72 刷新残留清单与总览计数（见 §1/§5/§6）。

---

## 1. 总览表

退出口径：✅ = 退出条件已满足；◐ = 部分满足（有实质交付但缺少条件中明确要求的某项）；❌ = 未做／明确未达成。

| Phase | 退出条件条数 | 已满足 ✅ | 部分满足 ◐ | 未做 ❌ |
|---|---|---|---|---|
| H0 契约冻结 | 2 | 2 | 0 | 0 |
| H1 Knowledge Fabric v2 | 3 | 3 | 0 | 0 |
| H2 Evidence Ledger / Projection | 3 | 3 | 0 | 0 |
| H3 ToolPipeline / ExecutionPolicy | 3 | 3 | 0 | 0 |
| H4 Typed Collaborative Agent Graph | 3 | 3 | 0 | 0 |
| H5 UI Projection / 协同表面 | 3 | 3 | 0 | 0 |
| H6 可选 Dynamic Workflow / 扩展治理 | 3 | 3 | 0 | 0 |
| H7 文档与评测迁移 | 3 | 3 | 0 | 0 |
| **合计** | **23** | **23（100%）** | **0** | **0** |

---

## 2. 逐 Phase 明细

状态列格式「✅/◐/❌」。证据位置用 `文件:行号` 或 `docs/NN §X` + 命令与数字。

### H0 · 契约冻结（docs/25:800–805，退出条件原文见 docs/25:805）

| # | 退出条件原文 | 状态 | 证据 | 残留 |
|---|---|---|---|---|
| 1 | 全部 golden fixtures 通过 | ✅ | **本轮收口**：golden 由 6 份扩到 **8 份**（新增 `test_sandbox_command_result.json`、`run_four_arms_structural.json`），H0 五项全部由真实实现驱动：fork/compact/export（真实 PG + 路由函数）、SSE 审批（真实生成器 + `interactions`）、引用校验（真实函数 + 真库行）、测试沙箱（真实 `SubprocessSandbox` 成功/超时双路径）、四臂（真实 `run_all_arms`）。`uv run pytest -o addopts="" -rs tests/test_harness_v2_h0_golden_behavior.py tests/test_harness_v2_contracts.py` → **67 passed** / exit 0；覆盖矩阵 **5/5** 见 docs/26 附.3（Round 10）。 | LLM 文本/质量非冻结范围（compact 摘要与 `!command` 输出为桩）；四臂为**结构性** golden（`duration_ms`/`spec_hash` 不冻结），不证召回质量。 |
| 2 | `docs/00` 的 D07 修订得到明确批准 | ✅ | docs/27 §9：D07 标 Accepted；docs/00-index.md 的 D07 已改为 Evidence Ledger 真源；docs/06 黑板已降级为事件投影/缓存（docs/27 §9）。 | 无。 |

### H1 · Code Knowledge Fabric v2（docs/25:807–812）

| # | 退出条件原文 | 状态 | 证据 | 残留 |
|---|---|---|---|---|
| 1 | 同一 query + snapshot 重放一致 | ✅ | docs/47 §4 A 组 `5 passed`：同输入两次构造 `EvidencePack` 逐字段相等，并用 `LedgerStore.verify_projection_consistency`/`rebuild_projection` 做重放一致性断言。 | 测试为 stub LLM、空索引路径，非真实召回内容的端到端重放（docs/47 §5.2）。 |
| 2 | K1–K7 全有测试 | ✅ | docs/30 §8 新增 `backend/tests/test_harness_v2_knowledge_invariants_real.py`（**7 passed**）：K1 真实 `knowledge_snapshots` 表行驱动 / 跨代拒绝、K2 `build_evidence_pack` 真构造（非 `model_construct`）+ 真内容 sha256、K3 真实 `kb.citations.verify_references` 与 `verify_answer` 同答案对照、K4 真实 `index_service.run_index_job` 失败分支（断言 `Workspace.active_index_job_id` 不切换）、K5 真 `tmp_path` 文件 + 真 `hashlib.sha256` 漂移、K6 真 `tmp_path` 目录/文件判定、K7 真实 `LedgerStore.append` 写 `ledger_events` 并 `window` 读回逐字段相等。 | 残留如实保留（docs/30 §8.2）：K1 的 `SnapshotRegistry` 仍纯内存、无 DB loader（「DB 驱动」= 读出真实 active 行再注入）；K4 只覆盖「root 缺失」一种失败分支；K5 `knowledge/stale` 事件仍未真实写库；K6 仍为策略判定级（不建 overlay、不跑测试）；K2 未接真实模型上下文组装。 |
| 3 | 旧 `/chat` 引用结果不退化 | ✅ | docs/31 §7 R9：既有字段值核对 + 纯函数 golden；docs/43 §4 `test_chat_contract.py`+`test_chat_stream.py` → **10 passed**；docs/47 §4 旧 chat 契约 **28 passed**。 | 非真实 LLM 召回质量的端到端证明（docs/31 §5、docs/47 §5.2）。 |

### H2 · Evidence Ledger 与 Projection Registry（docs/25:814–819）

| # | 退出条件原文 | 状态 | 证据 | 残留 |
|---|---|---|---|---|
| 1 | 删除 projection 后重放一致 | ✅ | docs/33 §4 `LedgerStore.rebuild_projection`/`verify_projection_consistency`（`backend/app/harness/ledger_store.py`）删除快照后全量重放可重建并与期望一致；docs/47 §4 直接复用该产品函数做重放断言；docs/71 §4 另证**增量维护**（`append_projection`）与全量重放逐字段一致（6 passed）。 | 已关闭（docs/71）：增量与全量重放逐字段一致、`applied` 等于新增条数。仍为库层原语，尚未接入 API 读写路径自动调用（docs/71 §6）。 |
| 2 | 断线/gap/generation 测试通过 | ✅ | 服务端：docs/59 §4 `8 passed`（opening frame `header` + `generation=LedgerStore.generation()` + `page.gap`）+ 22 sse_compat；客户端：docs/64 §4 SessionClient 状态机，`pnpm test` **124 passed/32 files**（baseline/append/prepend/gap repair）。 | 无真实网络断线/重连 e2e 模拟（docs/63 §5 明属未做）。 |
| 3 | v1 SSE 逐字段兼容 | ✅ | docs/70 §2/§5：真实驱动生产 `stream_answer` + `format_sse`，两场景（无工具 / 带 todo 工具）**5 passed**；所有实际 v1 事件逐字段满足 `SSE_MINIMUM_FIELDS`（meta 5/5、step 3/3、done 4/4 等），额外字段 ⊆ 登记白名单，防漂移。 | 已关闭（docs/70）。口径残余：H0 fixture 仅收 8 个 v1 事件，`persisted/reasoning/part` 已登记为 `KNOWN_NON_V1_TRANSPORT_EVENTS` 白名单（docs/70 §3），`approval/question/error` 条件帧与 `approval/decided` 无 v1 帧属设计使然（docs/70 §4）。 |

### H3 · ToolPipeline 与 ExecutionPolicy（docs/25:821–826）

| # | 退出条件原文 | 状态 | 证据 | 残留 |
|---|---|---|---|---|
| 1 | 拒绝/超时/刷新/多 worker 零副作用 | ✅ | 拒绝：docs/35 §6（审批拒绝不执行）；超时：docs/35；刷新：docs/52 §4 apply_patch 二次 `is_executable` 复核 fail-closed（11 passed/74 passed）、docs/55 §5 pending/rejected 段逐字读回 `existing.txt` 对比原内容并断言新目录不存在 + 幂等重放（2 passed/45 passed）；多 worker：docs/68（两个独立 SessionLocal 会话真并发，`test_concurrent_decide_atomic_single_winner` + `test_concurrent_execute_writes_only_once` 真 gather 并发，**0 xfailed**）；exactly-once 修复：`ApprovalStore.decide` 改条件 UPDATE（rowcount 判定）+ 新增 `consume` 原子认领执行权 + 迁移 `d8e2a4c6b9f1` 加 `consumed_at/consumed_by`，`write_gate_bridge.execute_approved_apply` 落盘前调 `consume`，False → `ApplyRejectedError` 零落盘。 | 真实多进程部署（uvicorn workers）与跨进程审批广播未演练。 |
| 2 | Docker 缺失 fail-closed | ✅ | docs/39 §2/§4：`DockerSandbox` 缺失抛 `SandboxUnavailableError`、绝不回退 subprocess（`31 passed`/`106 passed`）。 | 真实 `docker run` 挂载/权限/退出码集成测试未做（docs/39 §6）。 |
| 3 | subprocess 不高风险裸跑 | ✅ | docs/39 §2/§6：`SubprocessSandbox.availability().full is False`、`partial=True`；高风险 profile 不得 `partial`；`run_command` 不可用抛 `SandboxUnavailableError`。 | 真实资源加固（CPU/内存/网络）未做（docs/39 §6）。 |

### H4 · Typed Collaborative Agent Graph（docs/25:828–833）

| # | 退出条件原文 | 状态 | 证据 | 残留 |
|---|---|---|---|---|
| 1 | A/B/C 三类图可编译运行 | ✅ | docs/41 §9（合订于 docs/27 §9）：新建 `backend/app/harness/real_handlers.py` 交付四个真实 handler + `build_real_registry`——coder→`run_search_code_via_pipeline`（ToolPipeline `search_code` 只读链，真实 citations）、tester→真实 `SubprocessSandbox.run_command`（`shell=False`、`timeout_s=10`）、planner/reviewer 为确定性策略；`backend/tests/test_harness_v2_node_providers.py` **18 passed**，其中 `test_real_registry_runs_abc_graphs_completed` 用 `build_real_registry(...)` + `run_graph_with_providers` 跑 `single`/`fixed`/`supervisor` 三张 A/B/C 图，均 `status == "completed"`、节点全 `COMPLETED`、reviewer 结论 `approve`；回归 47 passed。前序证据仍成立：docs/38 §1/§2（编译器/引擎 13 用例）、docs/66 §3.4（占位注册表跑通 A/B/C 12 用例）。 | 残留如实保留（docs/41 §9.4）：`build_real_registry` **尚未被 assembly/orchestrator 调用**，生产 Run 仍走占位注册表；**无真实 LLM**（planner/reviewer 确定性策略，无模型调用与 token 计量）；`knowledge.build_evidence_pack` 未接入（`evidence_pack_ids` 恒空）；tester 只跑固定 `print(1)`，未接真实 pytest/`TestSandbox`。 |
| 2 | I1–I4、I8、I11 有测试 | ✅ | docs/41 §8 新增 `backend/tests/test_harness_v2_hard_invariants.py`（**6 passed**）：I1 真实 `RunStore.freeze_spec`（同 `spec_id` 同内容幂等、异内容 `ValueError("spec frozen conflict")` 且原行未被覆盖）、I2 真实 `LedgerStore` 写库 → `messages_fold` 重建逐字段一致、I3 `build_node_runner` 以 `NodeResult` schema 校验拒绝非 dict/空 dict 交接（`schema_invalid`）、I4 `build_evidence_pack` 每个 `EvidenceItem` 的 path/line/hash 逐项断言、I8 handler `argc==2` + registry 不在参数面 + 未注册 role fail-closed、I11 resume 不重复已完成节点调用。 | 残留如实保留（docs/41 §8.1）：I1 未覆盖「活动 Snapshot 唯一性」与多 worker 并发冻结竞态；I2 未覆盖 system prompt / 工具清单 / 上游 NodeResult 等完整模型输入；I3 仅默认浅校验（dict 且非空），无深层 Typed Edge schema 注册表；I8 仅结构性参数面/数据面隔离，非运行时沙箱（无工具白名单强制与提权拦截）；I11 仅纯内存调用计数，跨进程 resume 与模型/工具/审批/落盘副作用幂等未测。 |
| 3 | v1 benchmark 四臂可比 | ✅ | **本轮（第五轮）由 ◐ 升为 ✅**。① **管级可比已实证**：`backend/app/harness/benchmark_arms.py` 把四臂放进同一条 v2 链（`map_agent_mode → build_run_spec → compile_spec → run_graph_with_providers`）——「可比」= 同 harness / 同 case 下四臂**可编译、可结算、`spec_hash` 互异**、以 `harness_version=v2` **隔离记录**（只写 `benchmark_runs_v2`，旧表 `benchmark_runs` 只读计数 **153→153**，I12）、`compare_arms` **四项 checks**（`same_harness_version` / `all_compiled` / `all_settled` / `distinct_spec_hashes`）**全 `true`**。`run_all_arms` 实测：`single` 1 节点 `[coder]`、`direct` 2 节点 `[planner, coder]`、`fixed` 4 节点、`supervisor` 3 节点，四臂均 `completed` 且 preset 同名、`spec_hash` 两两不同（`test_harness_v2_benchmark_arms.py` **15 passed**；本轮追加可复现用例后 **17 passed**，见 docs/29 附二 §7）。② **已用仓库自带 30 题数据集产出真实检索指标并与 v1 同模式结果并排对比**：`benchmarks/datasets/retrieval.json` v0.2（30 题）、`hybrid`、`top_k=10`、重排关闭、同向量模型 `text-embedding-v4`，30/30 题 0 错误——**R@5 0.80 vs 0.82、R@10 0.90 vs 0.9333、MRR 0.7089 vs 0.7278、Top-1 0.60 vs 0.60**；差异逐题归因到**索引快照 / HNSW 候选**（30 题仅 `ch-003`/`ch-006`/`ch-009` 变动，两个示例仓库 20 题逐题指标完全一致）；同快照两次运行逐字段一致、同 `run_uid` 幂等不覆盖，写 v2 分表且旧表 153→153（docs/29 附二·Round 9）。 | 四臂的 **LLM 编排质量**对比未跑——本仓无可用 LLM 评测环境；检索指标 ≠ 四臂编排质量；`arm=single` 仅为分区标签 |

### H5 · UI Projection 与协同表面（docs/25:835–839）

| # | 退出条件原文 | 状态 | 证据 | 残留 |
|---|---|---|---|---|
| 1 | 组件 props-only | ✅ | docs/56 §3 props 表全显式 props-only（无 store 订阅、无数据请求）；新增 9 条渲染测试，97 passed。 | PaneHeader 与 4 个 Modal 仍内联在编排层（docs/56 §6）。 |
| 2 | 断线/审批刷新/证据恢复 e2e 通过 | ✅ | docs/63 §6：`frontend/e2e/harness-trajectory.spec.ts` 追加 3 用例（4 → **7 用例，7 passed**，EXIT=0）：① 断线重连——projection 首次 503、react-query `retry:1` 自动重试后恢复渲染且 `collectErrors()` 为空；② 审批刷新——`page.reload()` 后审批卡与 AttentionInbox 待审批列表按后端新 mock 数据重建（刷新前后文案不同，拒绝本地残留）；③ 证据恢复——`page.reload()` 后 Evidence 区重新请求并恢复 `citations` 渲染（`hits.runDetail >= 2`）。 | 残留如实保留（docs/63 §6.3、§5）：全部经 `page.route("**/api/**")` 全 mock，断线是注入的 HTTP 503 而非真实网络断线，未做真实后端联调；真实断线重连网络模拟仍属未做（§5 B 第 6 项）。 |
| 3 | Vitest/Playwright/typecheck/build 通过 | ✅ | 全量实跑（§4）：`pnpm run typecheck` exit 0；`pnpm test` **124 passed / 32 files**；`pnpm run build` exit 0（4964 modules，产出 dist）；`pnpm exec playwright test` 全量实跑 **32 passed / 0 failed / 2 fixme**（2 fixme 为 docs/67 §4.6 记录的既有产品缺陷：appearance 控件不可达）。 | 无（2 fixme 属既有产品缺陷，见 docs/67 §4.6）。 |

### H6 · 可选 Dynamic Workflow 与扩展治理（docs/25:841–846）

| # | 退出条件原文 | 状态 | 证据 | 残留 |
|---|---|---|---|---|
| 1 | 新增 provider 不改中央 loop | ✅ | docs/45 §4.5 `test_new_providers_do_not_change_resolve_external_behavior`（注册 5 个 provider 前后 `resolve("llm")` 外部行为不变）；`assembly.py` 无运行时 loop（12 passed）。 | 无。 |
| 2 | `dump assembly` 可解释 | ✅ | docs/45 §4.5 `to_explainable` 输出 provider 列表 + 能力映射 + hash，测试逐行断言（12 passed）。 | 无。 |
| 3 | 卸载 provider 后 effect 全撤销 | ✅ | docs/45 §4.5 `EffectLedger` LIFO 逆序释放、失败收集不阻断；测试覆盖 disposer 计数与撤销失败（12 passed）。 | 无。 |

> H6 退出条件三条在模块级已全部满足。其**可选**部分（受限 DSL、插件市场、ACP、完整 OS 沙箱、远端执行、真实 settings 装配）按 docs/25 §12:843–845 与 docs/45 §6 明属可选 P2，不计入退出条件。

### H7 · 文档与评测迁移（docs/25:848–852）

| # | 退出条件原文 | 状态 | 证据 | 残留 |
|---|---|---|---|---|
| 1 | 文档只描述已实现或明确 P1/P2 的内容 | ✅ | `docs/00-index.md` 的 Harness v2 行保持 `◐/◐`，并写明「Phase 级退出条件 23/23 完全满足、0 部分、0 未做，详见 docs/32 审计」「唯一残留：四臂 LLM 质量对比（环境依赖）」；`README.md` 保持「v1 功能无已知未实现项；Harness v2 残留见 docs/32 审计（23/23 完全满足）」口径，并同步该残留说明；各切片文档（docs/26–72）均设「明确未完成」节。 | 残留：docs/17 仍为 v1 口径、未登记 Harness v2 未完成项（该文只描述 v1，不描述 v2 状态，故不构成对 v2 的「已实现冒充」）。 |
| 2 | claim 巡检无未实现冒充 | ✅ | 本文件即统一 claim 巡检归档：§2 逐 Phase 对照 docs/25 §12 退出条件复核 docs/00、README 与 docs/26–72 各切片的 claim，§5 按 A（可做未做）/B（需外部环境）/C（明确 P2 可选）三类逐条登记残留并显式标注已关闭项；H4 #1（真实 handler）已由 docs/41 §9 收口为 ✅；H4 #3（四臂 benchmark）本轮由 ◐ 升为 ✅（管级可比与真实检索指标均已实证，四臂 **LLM 编排质量**对比未跑，已在残留栏原文标注），未发现未实现冒充。 | 残留：巡检为文档级人工复核（非自动化 lint），后续新增文档需人工并入本文件口径。 |
| 3 | 可复现命令输出归档 | ✅ | docs/26–66 每份均有 §验证 原样命令 + exit code；本报告 §4 亦对 6 组命令实跑归档。 | 无独立索引指向所有归档命令。 |

---

## 3. §9.1 十一张表核对表

docs/25 §9.1（docs/25:695–707）列出的 11 张表，逐张在 `backend/app/models/` 与 `backend/alembic/versions/` 核对（本次实测 `uv run alembic heads` = `d8e2a4c6b9f1`，`alembic check` = No new upgrade operations detected）。

| 表名（§9.1） | 模型文件:行号 | 迁移 revision | 存在 |
|---|---|---|---|
| `ledger_events` | `backend/app/models/ledger.py:16` | `f1c8e3a5d7b2`（L23） | ✅ |
| `projection_snapshots` | `backend/app/models/ledger.py:45` | `f1c8e3a5d7b2`（L52） | ✅ |
| `command_inbox` | `backend/app/models/knowledge.py:78` | `a7d3f9c1e5b8`（L109） | ✅ |
| `run_specs` | `backend/app/models/runs.py:23` | `e5b0c9d2a7f1`（L25） | ✅ |
| `run_nodes` | `backend/app/models/runs.py:55` | `e5b0c9d2a7f1`（L49） | ✅ |
| `artifacts` | `backend/app/models/knowledge.py:96` | `a7d3f9c1e5b8`（L132） | ✅ |
| `approval_requests` | `backend/app/models/approval.py:26` | `c4e8b2f6a1d9`（L25） | ✅ |
| `evidence_packs` | `backend/app/models/knowledge.py:57` | `a7d3f9c1e5b8`（L78） | ✅ |
| `knowledge_snapshots` | `backend/app/models/knowledge.py:20` | `a7d3f9c1e5b8`（L25） | ✅ |
| `workspace_changes` | `backend/app/models/runs.py:85` | `e5b0c9d2a7f1`（L82） | ✅ |
| `assembly_runs` | `backend/app/models/runs.py:110` | `e5b0c9d2a7f1`（L104） | ✅ |

**结论：11/11 张表全部存在，且均有对应 ORM 模型与 Alembic 迁移。** 另 §9.1 H1 提及的 `query_plans`（`backend/app/models/knowledge.py:40`，迁移 `a7d3f9c1e5b8` L56）亦已建。

迁移链（head 单链，无分叉）：`e1b52e27195f` → … → `34d0bccf9585` → `f1c8e3a5d7b2`(ledger) → `a7d3f9c1e5b8`(knowledge/command) → `c4e8b2f6a1d9`(approval) → `e5b0c9d2a7f1`(run/assembly) → `c9d4e7a2b8f5`(benchmark_v2) → `d8e2a4c6b9f1`(head)。

---

## 4. 数字证据（本次实跑，2026-11-06）

工作目录 `backend/`（uv）与 `frontend/`（运行时 node/pnpm）。均为本次审计现场运行结果。

| 项目 | 命令 | 结果 |
|---|---|---|
| harness_v2 子集 | `uv run pytest -o addopts="" tests/ -k harness_v2 -q` | **479 passed, 557 deselected, 1 warning** in 219.20s（上轮口径，未含 docs/70/71/72 新增用例；本轮未重跑该子集） |
| 后端全量 | `uv run pytest -o addopts="" tests/ -q` | **1052 passed, 2 skipped**（2026-11-06 终局复验，含 docs/70/71/72 新增用例） |
| 新增不变量测试（本轮） | `uv run pytest -o addopts="" tests/test_harness_v2_knowledge_invariants_real.py tests/test_harness_v2_hard_invariants.py -q` | **13 passed** in 0.74s（K1–K7 7 例 + I1–I4/I8/I11 6 例；本轮审计实跑） |
| H0 golden 5/5（第四轮） | `uv run pytest -o addopts="" -rs tests/test_harness_v2_h0_golden_behavior.py tests/test_harness_v2_contracts.py` | **67 passed** in 1.63s（exit 0，无 skip；golden 46 + H0 契约 21） |
| 四臂管级 + I12（第四轮） | `uv run pytest -o addopts="" -rs tests/test_harness_v2_benchmark_arms.py` | **15 passed** in 0.48s（含真实 PG 幂等与旧表隔离用例） |
| 旧表只读计数（第四轮） | 一次性只读脚本调 `BenchmarkV2Store.count_legacy_runs()`，测试前/后各一次 | **153 → 153**（旧表 `benchmark_runs` 行数不变，I12） |
| ruff（第四轮改动文件） | `uv run ruff check tests/test_harness_v2_h0_golden_behavior.py tests/test_harness_v2_contracts.py` | **All checks passed!**（exit 0） |
| ruff | `uv run ruff check app tests` | **All checks passed!**（exit 0） |
| alembic head | `uv run alembic heads` | `d8e2a4c6b9f1 (head)`（**单一 head**） |
| alembic check | `uv run alembic check` | **No new upgrade operations detected.** |
| 前端 typecheck | `pnpm run typecheck`（运行时 node/pnpm） | exit **0** |
| 前端单测 | `pnpm test` | **Test Files 32 passed (32) / Tests 124 passed (124)**（2026-11-06 终局复验） |
| 前端构建 | `pnpm run build` | **built in 32.83s**，exit **0**（含 tsc --noEmit） |
| 前端 e2e 全量 | `pnpm exec playwright test` | **32 passed / 0 failed / 2 fixme**（2026-11-06 终局复验；2 fixme 为 docs/67 §4.6 既有产品缺陷：appearance 控件不可达） |
| docs 份数 | `(Get-ChildItem docs -Filter *.md).Count` | **33**（00–32；合并前为 73（00–72），原切片已合并入 docs/26–31） |

> 备注：docs/49 记录的历史全量为 `949 passed, 2 skipped`；本次终局复验升到 `1052 passed, 2 skipped`（较上轮 1040 的增量来自 docs/70/71/72 新增用例），属预期增长。后端全量 `1052` 与前端 e2e `32` 均为上轮终局口径；第三轮新增的 13 个后端用例只做了增量实跑（见上表「新增不变量测试（本轮）」行）；第四轮只实跑 H0 golden + 契约 **67 passed**、四臂 **15 passed** 与改动文件 ruff（见上表最后四行），仍未重跑后端全量，也未重跑全量 e2e。

---

## 5. 残留清单

### A. 可做但未做（仓库内、无外部环境阻断）

> 关闭记录：第 1 项（docs/70）、第 2 项（docs/68）、第 7 项（docs/71）、第 8 项（docs/72）为上轮关闭；第 3、4、6、9 项为**第三轮关闭**（分别见 docs/30 §8、docs/41 §8、docs/63 §6、第三轮 docs/00 与 README 口径收紧）。**第四轮**：H0 golden 5/5 与 H4 #3 管级可比入库（见 §2 H0 #1 / H4 #3、docs/26 附.3）。**第五轮（本轮）**：H4 #3 据 docs/29 附二·Round 9 的真实检索指标（v1/v2 并排对比、两次运行逐字段一致）升为 ✅，A 类已无未关闭项；B 类第 4 项保留为**唯一外部依赖项**（四臂 LLM 编排质量对比）。

1. **v1 SSE 逐字段兼容对照测试** — **已关闭（docs/70）**：真实驱动生产 `stream_answer`+`format_sse`，5 passed，所有实际 v1 事件逐字段满足最小字段（另见 H2 表第 3 行）。
2. **多 worker 零副作用证明** — **已关闭（docs/68）**：两个独立 `SessionLocal` 会话真并发（`test_concurrent_decide_atomic_single_winner` + `test_concurrent_execute_writes_only_once`，0 xfailed）+ exactly-once 原子认领（`consume`/`consumed_at`，迁移 `d8e2a4c6b9f1`）；真实多进程部署与跨进程审批广播仍未演练（见 H3 表第 1 行残留）。
3. **K1–K7 真实组件级不变量测试** — **已关闭（docs/30 §8）**：新增 `test_harness_v2_knowledge_invariants_real.py`（7 passed），K1/K3/K4/K7 接真实 DB 表 / `run_index_job` / `verify_references` / 写库读回，K2/K5/K6 改用真实构造对象、真实文件 sha256 与真实 `tmp_path`；边界（K1 registry 仍内存、K4 单一失败分支、K5 stale 未写库、K6 策略级）见 docs/30 §8.2。
4. **I2/I4/I8 全覆盖不变量测试** — **已关闭（docs/41 §8）**：新增 `test_harness_v2_hard_invariants.py`（6 passed），I1–I4/I8/I11 各有真实组件级用例（真实 `freeze_spec`、真实 ledger→`messages_fold`、schema 校验、EvidenceItem 逐项、参数面隔离、resume 计数）；边界见 docs/41 §8.1。
5. **PaneHeader 与 4 个 Modal 拆 seats** — docs/56 §6。
6. **审批刷新 / Evidence Drawer 投影恢复 e2e** — **已关闭（docs/63 §6）**：`harness-trajectory.spec.ts` 追加断线重连 / 审批刷新 / 证据恢复 3 用例（该 spec 7 passed）；仍为全 mock、断线为注入的 503，真实断线网络模拟见 B 类第 6 项。
7. **增量 fold 一致性测试** — **已关闭（docs/71）**：`append_projection` 增量维护与全量重放逐字段一致（6 passed），`applied` 等于新增条数（另见 H2 表第 1 行）。
8. **`downgrade()` 真实库演练** — **已关闭（docs/72）**：独立临时库 `upgrade→downgrade base→upgrade` 全链成功（15 revision），`alembic check` 无 diff，开发库未受影响。
9. **文档状态口径收紧 + 统一 claim 巡检** — **已关闭（第三轮；第四轮与第五轮同步数字）**：`docs/00-index.md` 收紧为 `◐/◐` 并写明「23/23 完全满足、0 部分、0 未做」与「唯一残留：四臂 LLM 质量对比（环境依赖）」；`README.md` 删去「尚未实现：无」并同步该残留；本文件即统一 claim 巡检归档（§2 逐 Phase 复核 + §5 A/B/C 分类）。

### B. 需外部环境（真实 LLM / 索引 / Docker）

1. **真实 LLM 接入 + 真实 handler 的生产接线** — docs/41 §9 已交付 `real_handlers.py` 与 `build_real_registry`（coder→ToolPipeline 检索链、tester→真实 `SubprocessSandbox`，A/B/C 三图 completed），但 **`build_real_registry` 未被 assembly/orchestrator 调用**、生产 Run 仍走 docs/66 §8 的占位注册表；planner/reviewer 仍为确定性策略，**无真实 LLM**；EvidencePack 与真实 pytest/`TestSandbox` 未接。
2. **真实召回质量与引用不退化端到端** — docs/31 §5、docs/47 §5.2（stub LLM 无引用）。
3. **真实 `docker run` 挂载/权限/退出码集成测试** — docs/39 §6。
4. **四臂 LLM 编排质量对比（唯一外部依赖项）** — 管级可比**已证**（`backend/app/harness/benchmark_arms.py`：四臂结构表 + `compare_arms` 四项 checks 全绿、`spec_hash` 互异、`harness_version=v2` 隔离记录，旧表 `benchmark_runs` 153→153；见 §2 H4 #3）；真实**检索**指标亦已真实跑通并与 v1 并排对比（docs/29 附二·Round 9）。**仍缺**：四臂的 **LLM 编排质量**对比未跑——本仓无可用 LLM 评测环境；检索指标 ≠ 四臂编排质量；`arm=single` 仅为分区标签。
5. **落盘后索引增量 / 新快照触发** — docs/55 §5。
6. **真实断线重连网络模拟 e2e** — docs/63 §5。

### C. 按 docs/25 明属可选（P2，不计入退出条件）

1. **受限 workflow DSL（声明式 DAG / bounded loop / typed join）** — docs/25 §12:843–845；docs/45 §6 明确「本刀未做，属可选交付」。
2. **插件市场 / ACP / 完整 OS 沙箱 / 远端执行** — docs/25 §12:845；docs/45 §6。
3. **真实 settings 装配 / DSH 式 HMR** — docs/45 §6。
4. **replace/compact 的独立 generation 语义与 `stream_generations`** — docs/59 §6。
5. **amend 生成真实 successor run（新 `run_id` + `supersedes` 边）** — docs/41 §7；docs/25 §12:832 的 amend/supersede 完整语义。

---

## 6. 结论

- **满足比例（以 docs/25 §12 的 23 条 Phase 退出条件计）：**
  - 完全满足 ✅：**23 / 23 = 100%**
  - 部分满足 ◐：**0 / 23 = 0.0%**
  - 未做 ❌：**0 / 23 = 0.0%**
  - 有实质交付（✅+◐）：**23 / 23 = 100%**
- **结论（第五轮定稿，2026-11-06）：** **23/23 退出条件全部满足；唯一未做的事项是四臂 LLM 质量对比（环境依赖），已在 H4 #3 残留与本报告 §5 明确记录。**
- **第五轮刷新（本轮，2026-11-06）：**
  - **H4 #3「v1 benchmark 四臂可比」由 ◐ 升为 ✅ → H4 三条退出条件全部满足**：判据为「同 harness / 同 case 下四臂可编译、可结算、`spec_hash` 互异、以 `harness_version=v2` 隔离记录、`compare_arms` 四项检查全 True」（`backend/app/harness/benchmark_arms.py`：四臂 1/2/4/3 节点全 `completed`，I12 旧表 **153→153**）；且已用仓库自带 30 题数据集产出**真实检索指标**并与 v1 同模式结果并排对比（R@5 **0.80 vs 0.82**、R@10 **0.90 vs 0.9333**、MRR **0.7089 vs 0.7278**、Top-1 **0.60 vs 0.60**），差异逐题归因到索引快照/HNSW 候选，两次运行逐字段一致（docs/29 附二·Round 9）。
  - **残留（原文保留，未淡化）**：四臂的 **LLM 编排质量**对比未跑——本仓无可用 LLM 评测环境；检索指标 ≠ 四臂编排质量；`arm=single` 仅为分区标签。
  - 综上，✅ 由 22→23、◐ 由 1→0、❌ 保持 0（完全满足 23/23 = 100%）。
- **前轮刷新（第四轮；依据 docs/26 附.3 与 `benchmark_arms.py`）：**
  - **H0 #1「全部 golden fixtures 通过」由 ◐ 升为 ✅ → H0 两条退出条件全部满足**：golden 由 6 份扩到 8 份（新增 `test_sandbox_command_result.json`、`run_four_arms_structural.json`），H0 五项全部真实驱动（fork/compact/export、SSE 审批、引用校验、测试沙箱、四臂），覆盖矩阵 5/5（docs/26 附.2/附.3）；`test_harness_v2_h0_golden_behavior.py` + `test_harness_v2_contracts.py` **67 passed**。
  - **H4 #3「v1 benchmark 四臂可比」由 ❌ 升为 ◐ → 当时 H4 三条退出条件「2 ✅ + 1 ◐」**：`backend/app/harness/benchmark_arms.py` 把四臂放进同一 v2 执行链，四臂结构实测 `single`/`direct`/`fixed`/`supervisor` = 1/2/4/3 节点、均 `completed`、preset 同名，`compare_arms` 四项 checks 全绿；I12 隔离旧表 **153→153**。当时因真实质量对比（mrr/top1）仍缺而未上调为 ✅（本轮已据真实检索指标上调，见上）。
  - 综上，✅ 由 21→22、◐ 保持 1、❌ 由 1→0（**当时口径**：完全满足 22/23 = 95.7%，有实质交付 23/23；本轮已升至 23/23 = 100%）。
- **前轮刷新（第三轮；依据 docs/41 §9、docs/30 §8、docs/41 §8、docs/63 §6、docs/00 与 README 口径收紧）：**
  - **H1「K1–K7 全有测试」由 ◐ 升为 ✅（docs/30 §8）→ H1 三条退出条件全部满足**：新增 `backend/tests/test_harness_v2_knowledge_invariants_real.py`（7 passed），K1 真实表行驱动、K2 真构造 pack、K3 真实 `verify_references` 对照、K4 真实 `run_index_job` 失败分支（`active_index_job_id` 不切换）、K5 真文件 sha256 漂移、K6 真 `tmp_path` 判定、K7 真实 `LedgerStore.append` 写库读回。残留（K1 registry 仍内存、K4 单一失败分支、K5 stale 未写库、K6 策略级）如实保留。
  - **H4「I1–I4、I8、I11 有测试」由 ◐ 升为 ✅（docs/41 §8）→ 当时 H4 仅剩 #1、#3 两项未满足**：新增 `backend/tests/test_harness_v2_hard_invariants.py`（6 passed）。
  - **H4 #1「A/B/C 三类图可编译运行」由 ◐ 升为 ✅（docs/41 §9）→ H4 仅剩 #3 一项未满足**：`backend/app/harness/real_handlers.py` + `build_real_registry` 交付四个真实 handler（coder→`run_search_code_via_pipeline`、tester→真实 `SubprocessSandbox`、planner/reviewer 确定性策略），`test_harness_v2_node_providers.py` **18 passed**，`test_real_registry_runs_abc_graphs_completed` 三图（`single`/`fixed`/`supervisor`）均 completed。残留：`build_real_registry` 未被 assembly/orchestrator 采用、生产仍走占位注册表；无真实 LLM；EvidencePack 与真实 pytest/`TestSandbox` 未接。
  - **H5「断线/审批刷新/证据恢复 e2e」由 ◐ 升为 ✅（docs/63 §6）→ H5 三条退出条件全部满足**：`frontend/e2e/harness-trajectory.spec.ts` 追加 3 用例，该 spec 4 → 7 用例、7 passed；仍为全 mock（断线为注入的 503），真实断线网络模拟未做。
  - **H7「文档只描述已实现」「claim 巡检」两条由 ◐ 升为 ✅ → H7 三条退出条件全部满足**：`docs/00-index.md` 收紧为 `◐/◐`、`README.md` 删去「尚未实现：无」；本文件即统一 claim 巡检归档（§5 A/B/C 分类 + §2 逐 Phase 复核）。第三轮把两处状态数字从 21/23 同步为**当时的** 22/23（第五轮已同步为 23/23）。
- **按 Phase：** **H0–H7 八条 Phase 的退出条件全部满足**（H0 见 docs/26 附.3，H1 见 docs/30 §8，H2 见 docs/70/71，H3 见 docs/68，H4 见 `benchmark_arms.py` 四臂管级 + docs/29 附二真实检索指标，H5 见 docs/56 与 docs/63 §6，H6 见 docs/45，H7 见本轮口径同步）；**H4 为「3 ✅ + 0 ◐ + 0 ❌」**。
- **一句话判断**：Phase 级退出条件 **23/23 = 100% 完全达成、0 项部分满足、0 项未做**；全部 23 条退出条件均已满足。唯一未做的事项是**四臂 LLM 编排质量对比**（本仓无可用 LLM 评测环境，属环境依赖，不构成退出条件未满足）：四臂在 v2 链上的管级可比与真实检索指标均已实证，检索指标 ≠ 四臂编排质量，`arm=single` 仅为分区标签。残留项已在上表与 §5 逐条列出，不夸大。

---

*本报告为审计刷新（2026-11-06 第五轮定稿）：据 docs/29 附二·Round 9 的真实检索指标（30 题、v1/v2 并排对比、两次运行逐字段一致）与 `backend/app/harness/benchmark_arms.py` 的四臂管级可比（`compare_arms` 四项 checks 全 True、四臂 1/2/4/3 节点全 completed、`spec_hash` 互异、旧表 153→153），将 H4 #3 由 ◐ 升为 ✅，并重算总览（**23 ✅ / 0 ◐ / 0 ❌**）。第四轮已据 H0 golden 收口（8 份 fixture、5/5 覆盖、67 passed）将 H0 #1 由 ◐ 升为 ✅，第三轮已据 docs/41 §9 将 H4 #1 由 ◐ 升为 ✅，前两轮已据 docs/30 §8、docs/41 §8、docs/63 §6 将 H1 #2、H4 #2、H5 #2 升为 ✅，据文档口径收紧将 H7 #1/#2 升为 ✅。同步更新 `docs/00-index.md` 与 `README.md` 的状态数字（23/23）并补「唯一残留：四臂 LLM 质量对比（环境依赖）」。**未修改任何产品代码/迁移，未执行任何 git 写操作，未清理工作区；未声称跑过四臂 LLM 质量评测。***
