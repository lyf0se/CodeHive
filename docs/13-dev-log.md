# 13 开发与运维日志（问题 / 根因 / 解决）

> 记录开发过程中**踩过的坑和确定下来的解法**，供后续维护与论文「实现」章节引用。
> 只记非显然的问题：现象是什么、根因在哪、怎么修的、怎么验证的。
> 新条目追加在末尾，格式保持一致。

## 记录格式

```text
### YYYY-MM-DD 标题
- 现象：
- 根因：
- 解决：
- 验证：
- 相关文件：
```

---

## 2026-10-28 Windows 下 Maven 测试启动失败

- **现象**：Java 沙箱任务返回 `command_not_found` / `[WinError 2]`，pytest 正常。
- **根因**：Windows 上 `mvn` 实际是 `mvn.cmd`，`asyncio.create_subprocess_exec` 走
  CreateProcess，不能直接启动批处理文件。
- **解决**：`shutil.which("mvn")` 解析真实路径，Windows 且后缀为 `.cmd/.bat` 时用
  `cmd.exe /d /c <mvn>` 启动；没有用 `shell=True`，target 仍经过 `validate_target`
  白名单校验。
- **验证**：Java 示例 13 passed；新增 `test_maven_command_is_resolvable_on_windows`。
- **相关文件**：`backend/app/sandbox/subprocess_runner.py`、`backend/app/sandbox/base.py`

## 2026-10-28 测试 target 可注入命令

- **现象**：最初 `target` 直接拼进 pytest / Maven 参数，`; rm -rf /` 这类输入会进入命令行。
- **根因**：缺少输入白名单。
- **解决**：`validate_target` 只允许 `[\w./:\\#\[\]-]`，拒绝绝对路径、盘符、`..`、
  超长与 shell 元字符；API 层捕获后返回 400 `invalid_test_target`。
- **验证**：参数化单测覆盖 `../outside.py`、`D:\x`、`; rm -rf /`、`$(whoami)` 等。
- **相关文件**：`backend/app/sandbox/base.py`、`backend/app/services/test_service.py`

## 2026-10-28 向量接口单批上限 20 条

- **现象**：索引任务卡在 `phase=embedding` 不动，日志无异常。
- **根因**：embedding 网关对 `input` 数组有 20 条上限，我们按 32 条分批，请求被拒
  （400 `batch size is invalid`），后台任务在异常路径上表现成"卡住"。
- **解决**：`OpenAIEmbedder.batch_size = 16`，留出余量；返回维度与 `EMBEDDING_DIM`
  不一致时直接报错，不静默截断。
- **验证**：三个工作区重建索引完成；`qwen3.7-text-embedding` 返回 1024 维。
- **相关文件**：`backend/app/kb/embeddings.py`

## 2026-10-28 向量列维度在建表时固定

- **现象**：换用不同维度的 embedding 模型后检索报错。
- **根因**：`Chunk.embedding` 用 `Vector(settings.embedding_dim)`，维度在 `create_all`
  时就固定；PostgreSQL 不会自动改列。
- **解决**：运行时配置里 `embedding_dim` 强制回落到建表时的值，前端不允许改；换维度
  必须重建库并重新索引。文档写明这一限制。
- **验证**：`ai_settings` 保存时忽略请求里的维度，始终用 `settings.embedding_dim`。
- **相关文件**：`backend/app/models/index.py`、`backend/app/services/ai_settings_service.py`

## 2026-10-28 已有表不会自动加列

- **现象**：新增 `ai_settings` 字段后，老数据库启动报 `UndefinedColumn`。
- **根因**：项目用 `Base.metadata.create_all`，它只建新表，不给已存在的表加列。
- **解决**：`init_db` 里追加幂等 `ALTER TABLE ... ADD COLUMN IF NOT EXISTS`（轻量迁移），
  每条失败只记 warning，不影响启动。没有引入 Alembic，保持单机部署简单。
- **验证**：旧库直接启动成功，新列默认值正确。
- **相关文件**：`backend/app/core/db.py`

## 2026-10-28 检索并列键把指标抬高了 0.17

- **现象**：混合检索 MRR 0.9417，改成另一种并列规则后掉到 0.7708。
- **根因**：关键词分支分数是整数，大量 chunk 同分；`LIMIT 40` 取哪些行由并列顺序决定。
  当时用 `path` 作为并列键，`app/` 字典序排在 `tests/` 前，而评测集的 gold 大多在 `app/`。
- **解决**：所有分支统一改用 `md5(chunk.content)` 作为并列键——与路径无关、同一快照内
  稳定、重建索引后仍可复现。旧结果保留为 `audit`，论文只用新口径。
- **验证**：同一查询连续 8 次结果完全一致；两轮完整评测逐字段相同。
- **相关文件**：`backend/app/kb/retrieval.py`、`benchmarks/runner.py`

## 2026-10-28 MaaS 网关没有 rerank 接口

- **现象**：`/rerank`、`/v1/rerank`、`/rerank/text-rerank` 全部 404。
- **根因**：千问 MaaS 网关只代理 chat / embeddings，不代理重排序。
- **解决**：重排序单独配置 base URL，直连 DashScope 原生
  `https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank`；
  同一把 Key 可用（假 Key 会 401，已验证不是"接口不校验"）。请求体是
  `{"model","input":{"query","documents"},"parameters":{"top_n"}}`。
- **验证**：`qwen3-rerank` 对"订单总价如何避免为负"正确把 `total` 排到第一。
- **相关文件**：`backend/app/kb/rerank.py`、`backend/app/ai/catalog.py`

## 2026-10-29 Reviewer 自相矛盾把任务拖死

- **现象**：AB-1 的 multi 臂成功率 9/11，低于无 Reviewer 臂的 11/11。
- **根因**：Reviewer 每轮提出新要求且互相矛盾（先要求加 `countByCustomerId` 避免全量
  加载，下一轮又要求撤回、说改动不最小），Coder 在两套要求之间来回改，两轮返工耗尽。
  另一题里，为满足"补异常测试"的要求引入了循环导入，返工回路把错误放大。
- **解决**：结构性约束，不改 prompt 措辞——
  1. 输出拆成 `blocking_issues` / `suggestions`，只有 blocking 触发返工；
  2. 性能、风格、最佳实践、"不够最小"等软理由由程序降级为 suggestion；
  3. 上一轮评审回灌，禁止自相矛盾；
  4. 连续两轮驳回但 issue 集合不重叠时强制 pass（振荡熔断）；
  5. 测试通过 + 无 blocking 即 pass，不看模型给的 verdict。
- **验证**：v04 三臂 10/11、11/11、11/11；multi 的 tokens 从 107k 降到 70.5k，返工 0.64→0.09。
- **相关文件**：`backend/app/agents/change.py`

## 2026-10-29 端到端测试把示例仓库改脏

- **现象**：跑完一次 change 任务后，`examples/sample-python/app/repository.py` 多出
  `threading.Lock`，示例里"故意留的并发缺陷"被修掉了。
- **根因**：diff 审批通过后会真的写主工作区，测试脚本没有还原。
- **解决**：runner 每道题开始前断言 `git status --porcelain <workspace>` 为空，结束后
  `git checkout -- <workspace>` 还原并再次断言；整批结束再断言 `examples/` 干净。
  runner 拒绝把 CodeHive 仓库自身当实验对象。
- **验证**：四臂跑完 `git status -- examples/` 为空。
- **相关文件**：`benchmarks/runner.py`

## 2026-10-29 中文查询在关键词模式下召回为空

- **现象**：`keyword` 模式对纯中文提问返回 0 条。
- **根因**：`query_terms` 从中文里切出的 term 在英文代码里匹配不到；`ILIKE '%订单%'`
  自然没有命中。
- **解决**：不改代码，作为实验结论记录——纯关键词分支只适合标识符级查询，中文提问
  必须依赖向量分支。论文的 A 组实验里 keyword 臂 MRR 只有 0.42，正是这个原因。
- **验证**：`docs/09-evaluation.md` 12.5 节。
- **相关文件**：`backend/app/kb/retrieval.py`、`benchmarks/datasets/retrieval.json`

## 2026-10-29 supervisor 主 Agent 抢着写 diff

- **现象**：supervisor 臂在 3 道多文件任务上 2/3，成本是 multi 的 3.5 倍；失败题
  `no_patch`。
- **根因**：`propose_patch` 直接暴露给主 Agent，主 Agent 自己手写 unified diff，
  上下文行对不上被拒两次，12 次工具预算耗尽；同时反复 `list_dir`、整文件 `read_file`，
  单次调用上下文涨到 5 万 token。职责没有切开：主 Agent 既规划又编码。
- **解决**：主 Agent 不再拥有 `propose_patch`——要改代码必须 `spawn_subagent(coder)`
  拿回候选 patch，再用 `run_tests` 验证；`read_file` 限 40 行；第一步
  强制 `search_code` 或委派 retriever；旧工具结果折叠成摘要。
- **验证**：见 `docs/09-evaluation.md` 第 15 节（本轮仍在调优，结果以文档为准）。
- **相关文件**：`backend/app/agents/supervisor.py`

## 2026-10-29 unified diff 第二个 hunk 行号错位

- **现象**：真实 bug 修复任务里，第一个 hunk 正常，第二个 hunk 报
  `context mismatch at line 13`，patch 应用失败。
- **根因**：应用器在定位每个 hunk 时，把前面 hunk 的增删量又叠加到了
  `old_start` 上；`old_start` 本来就是原文件行号，导致第二个 hunk 偏移。
- **解决**：`cursor` 始终指向原文件，`old_start` 不再叠加 delta；同时允许在 ±20 行内
  用逐行上下文精确匹配重新定位，仍拒绝上下文不一致的 patch。
- **验证**：新增多 hunk（先插入再修改）单测；示例项目 `next_id` 加锁 patch 成功落盘，
  落盘后 14 passed。
- **相关文件**：`backend/app/kb/patch.py`、`backend/tests/test_patch.py`

## 2026-10-29 Supervisor Phase A：职责切开后仍未达标

- **现象**：主 Agent 去掉 `propose_patch`、限制 `read_file` 40 行、首步强制
  `search_code`、旧工具结果只留最近 3 条后，3 道难题 smoke 为 2/3，83883 tokens；
  同期 multi 为 3/3、33166 tokens。成功率仍低，tokens 约 2.5 倍。
- **根因**：`py-hard-001` 已修复（coder 子 Agent 成功），但 `jv-hard-001` 的 coder
  生成的测试漏了 `assertFalse` 静态导入，Maven 编译失败；主 Agent 12 次工具预算内
  没有机会再委派一次。折叠与 40 行限制降低了单次上下文，但没有解决 coder patch
  的编译正确率。
- **解决**：按任务约定“最多再改一轮 prompt/参数”，本轮不再调参；如实记录为负面结果，
  转入完整四臂实验。后续方向：coder 子 Agent 产出 patch 后先做编译/测试自检，
  或在 `run_tests` 失败后自动再委派一次 coder。
- **验证**：`benchmarks/results/2026-10-30-E-supervisor-phaseA-hard/agent_analysis.csv`
- **相关文件**：`backend/app/agents/supervisor.py`、`backend/app/agents/change.py`

---

## 2026-10-29 Docker Desktop 停机把后端和实验一起带走

- **现象**：`/api/health` 连不上，`docker ps` 报 `cannot find the file specified`；
  恢复 Docker 后看到 `codehive-postgres` / `codehive-redis` 都是 `Exited (255)`。
- **根因**：宿主机上的 Docker Desktop 停止运行，容器随之退出；uvicorn 只是连不上库而挂掉，
  日志里没有明显报错。正在跑的 v06 实验在 `GET /workspaces/{id}/index` 处中断。
- **解决**：`Docker Desktop.exe` 重新启动 → `docker start <两个容器>`（只启动，不动数据）
  → 重新起 uvicorn。runner 遇到 API 不可达会直接退出，所以重跑时给每个臂加一次重试。
- **验证**：`/api/health` 返回 `database: up`；重跑后四臂结果完整。
- **相关文件**：无（运维问题，记录备查）

## 2026-10-29 LLM 网关偶发断连污染了整臂实验

- **现象**：`multi` 臂 16 题里有 3 道、`supervisor` 臂有 5 道失败，错误都是
  `LLM request failed: Server disconnected without sending a response`，其中 5 道是
  第一次调用就断（`tool_calls=0`），成功率被压到 0.6875 / 0.4375。
- **根因**：外部网关偶发断连，`httpx` 没有重试；单次断连直接让 coder/主 Agent 失败，
  而 runner 把这种失败与"模型做错"混在同一列统计。
- **解决**：网关增加一次重试——传输层失败与 5xx 重试，4xx 立即返回；两臂用 `-v06b`
  重跑，断连归零。旧结果标为 `audit`，正式口径只认 `-v06b`。
- **验证**：重跑后 multi 0.8750、supervisor 0.8125，失败原因全部是真实问题
  （断言写错、补丁应用失败、预算耗尽）。
- **教训**：基础设施抖动会伪装成模型能力，**实验前必须先排除网络因素**；
  CSV 里应把 `error` 与 `status` 分开看，不要只统计 success_rate。
- **相关文件**：`backend/app/agents/gateway.py`、`benchmarks/runner.py`

## 2026-10-29 测试生成在 Java 上「生成了但跑不起来」

- **现象**：生成接口返回 200，但 Maven 退出码 1、输出里没有 `Tests run`；同一套逻辑在 Python 上正常。
- **根因**：两个问题叠加。
  1. 文件名固定写成 `<类名>GeneratedTest.java`，模型却自己把类命名为 `OrderTotalTest`；
     Java 要求 public 类名与文件名一致，Surefire 又按 `-Dtest=<类名>` 找测试，于是"零测试执行"。
  2. 上下文只给了目标方法那几行。模型看不到构造参数，臆造出带 `OrderStatus` 的构造器
     和不存在的 `OrderStatus.PENDING`，testCompile 直接失败。
- **解决**：
  1. 从生成代码里解析真实类名，文件路径与 `-Dtest` 都随类名走；
  2. 上下文改为**整份文件**（≤6000 字符，超长才退回目标行切片），并在 prompt 里明确
     "只能用文件里真实存在的构造参数与枚举值"。
- **验证**：`Order.cancel`、`OrderItem.subtotal` 各 3 passed；D 组 20 题见 docs/09 第 17 节。
- **相关文件**：`backend/app/services/test_generation_service.py`

## 2026-10-30 换 embedding 供应商踩的三个连锁坑

- **现象**：切到 `qwen3.8-flash` 后检索返回空；日志 `403 AccessDenied.Unpurchased`。
  换 DashScope `text-embedding-v4` 后索引任务又卡在 `phase=embedding` 不动；
  期间跑出来的 A 组 MRR 只有 0.20（正常应 0.9 左右）。
- **根因**（三层，逐层暴露）：
  1. MaaS 网关的 `qwen3.7-text-embedding` 与 flash 版都已无权限；
  2. `text-embedding-v4` 单批上限是 **10**，原实现按 16 一批，请求 400 后索引任务
     没有把失败状态写回，前端看起来一直在跑；
  3. 工作区 `active_index_job_id` 仍指向更早的 `hash-v1` 快照，于是"查询用 v4 向量、
     文档是 hash 向量"，余弦只有 0.06，检索几乎全错——而 `get_embedder()` 在 Key 缺失时
     会**静默退回 hash**，让这种退化更难发现。
- **解决**：
  1. embedding 供应商改为 `qwen-dashscope` + `text-embedding-v4`（同一把 Key 可用）；
  2. `OpenAIEmbedder.batch_size = 10`；
  3. `_build_embedder` 不再静默降级：云端 provider 缺 Key 或本地模型不可用时直接抛错，
     要 hash 必须显式 `EMBEDDING_PROVIDER=hash`；
  4. 重建全部索引，并用 self-cosine 校验（同一文本入库向量与实时向量应为 1.0）。
- **验证**：三工作区重建完成，self-cos = 1.0；A 向量组 R@5 0.9556 / MRR 0.8944。
- **教训**：模型/向量供应商切换后，**先跑一条 self-cosine 校验再跑实验**；否则
  "索引看起来是好的、实验数字也像真的"。
- **相关文件**：`backend/app/kb/embeddings.py`、`backend/app/services/ai_settings_service.py`

---

## 待办 / 已知限制

- **E 组样本量小**：v0.3 只有 11 题，v0.4 共 16 题；论文需要每臂重复 2~3 次。
- **rubric 由助手代评**：`benchmarks/results/2026-10-30-E-*-v06/agent_review.csv` 里的分数是
  Claude 按 `benchmarks/rubrics/agent_rubric.md` 逐题看 diff 与测试结果打的，**不是人类评分**。
  论文引用前请本人抽查至少 5 条（建议覆盖 2 个成功案例和 3 个失败案例）。
- **测试生成（T304）已实现**（2026-10-30 起）：异步接口 + 临时副本执行，D 组结果见
  `docs/09-evaluation.md` §17。
- **索引 worker 为死代码**：`app/workers/index_worker.py` 未被任何脚本引用，索引实际走
  FastAPI `BackgroundTasks`；保留是因为后续要拆成独立进程（见 `docs/17` F1）。

### 2026-10-30 · 检索与可信度优化

- 重排序接入问答与 Agent（此前只有手动搜索生效）；A 组 MRR 0.8611 → 0.9333。
- `chunks.embedding` 建 HNSW 索引；旧 pgvector 自动跳过。
- 回答引用校验：不存在的文件、越界行号标记为未核实，流式与非流式都返回。
- Supervisor 增加兜底 coder：主 Agent 没委派 coder 时补一次；E 组 supervisor 臂 0.8125 → 0.9375，no_patch 归零。
- 前端重页面改懒加载，去掉手动 vendor chunk；入口 HTML 不再预加载 Monaco（约 4MB → 0）。
- 文件级增量索引：未变文件直接复用符号/分块并重新解析关系；CodeHive 仓库全量 56.1s → 增量 5.2s。
- AB-4：索引支持 `chunk_strategy=ast|window`；A 组 AST MRR 0.8889 vs 窗口 0.7344。
- AB-2：新增 `agent_mode=direct`（直接读源码、不检索）作为无知识库基线。
- AB-2 结果：检索臂 0.75 vs 直读臂 0.50（16 题），小仓库上直读 token 更少但准确率低 25pp。
- 新增 rubric LLM 预标注脚本（输出 agent_review_llm.csv），三个臂的草稿分已汇总；正式分待人工。
- 正式 rubric 复核完成：single 11/16、direct 6/16、supervisor 14/16；修正 py-ref-001 数据集并重跑该题，分歧记录在 docs/09 §20.10。
- 运行详情页布局修复：流程图按容器宽度缩放、diff/轨迹不再横向溢出，窄编辑区改用容器查询。
- Test Lab：多项目仓库自动在唯一含 pyproject+tests 的子目录跑 pytest；去掉重复 -q 后能正确解析 132 passed；侧栏新增测试记录。
- 多轮对话：同一会话带最近 6 条历史（≤4000 字符）进 prompt；系统提示区分“代码事实”与“对话上下文”。
- 测试运行改为异步：POST /tests/run 立即返回 queued（202），后台执行，前端轮询；并发提交 409，运行期间健康检查 0.01s。
- 索引的文件读取与 tree-sitter 解析改用 asyncio.to_thread；136 文件全量索引期间 /health 中位 19ms、p95 30ms。
- 索引流水线：24 文件一批并行 stat/读取/解析，embedding 4 路并发；全量 136 文件 9.7–14s。
- mtime+size 短路：无改动重建不再读文件（shortcut_files=136），旧快照复用时会补写 mtime。
- 并行化后全量索引 10.9s，期间 /health 中位 11ms、p95 39ms。
- 测试生成也改为异步：POST /tests/generate 立即返回 202 + queued（0.17s），LLM 生成与临时副本执行转后台，前端轮询。
- 提示注入防护：扫描 + 定界包裹，问答返回 injection_warnings；Supervisor 工具结果同样扫描并记 note。
- Agent 回答引用校验：运行结果附带 verified_refs / unverified_refs，详情页提示。
- Skills：发现 .claude/skills 的 SKILL.md，/name 注入正文；@path 引用文件（路径守卫、限 3 个）。
- MCP：.mcp.json stdio 服务器（显式 enabled 才启动），工具转 function schema，两轮工具循环后流式回答；新增 /skills、/mcp 接口。
- Skill/MCP 目录改为 .agent / .codehive（不再默认 .claude），新增 .codehive 示例技能与配置说明。
- MCP 支持 Streamable HTTP（url）；输入菜单支持 ↑/↓ + Enter 选择；技能正文上限 8k 字符。
- 用户级目录修正为 ~/.agents；新增 AGENT.md/AGENTS.md（项目+全局）注入问答与 Supervisor/规划/分析；内置 4 个与本项目相关的技能。
- 问答改为真 Agent 循环：内置 search_code/read_file/list_dir/todo_write/remember，工具循环移入流式生成器以支持中断；新增 step/todo SSE 事件与前端展示。
- 长期记忆 .codehive/memory.md + /remember；从 ~/.claude.json 导入 MCP 服务器（.codehive/mcp.json 已 gitignore）。
- 统一 AGENT.md 约定：去掉 .agent 与 SKILL.md，.codehive 优先于 .agents；内置模板迁移到 .codehive/agents/<name>/AGENT.md；新增 docs/15 设计文档。
- Phase 2 完成：嵌套 `AGENT.md`（当前文件目录逐层向上，`AGENT.override.md` 优先）、上下文压缩、技能 `allowed-tools` / `$ARGUMENTS` / `!command` / `context: fork`、只读子代理 `run_subagent`。
- 技能里的 `!command` 需显式 `allowed-tools: Bash`；命中危险模式（`rm -rf`、`git push`、`git reset --hard`、`curl | sh` 等）走审批弹窗，拒绝后模型转为询问用户。
- 上下文压缩：窗口外积压 ≥10 条消息时调用一次 LLM 折叠进 `conversations.summary`（≤1200 字符），后续每轮以 system 消息复用；实测 20 条消息 → 摘要 + 最近 6 条。
- 子代理：`run_subagent` 只读、独立上下文、最多 4 轮，同一批调用并发；`context: fork` 的技能走同一通道。实测两个子代理并行返回 2.6k/2.9k 字符结论。
- 修复工具循环尾部空回答：部分网关在“带 tool 历史、不传 tools”的流式请求里只返回 `tool_calls`，改用 `tool_choice=none` 强制出正文，并把模型在循环里已经写好的回答直接复用。
- 新增内置技能 `git-summary`（`!git log/status/diff --stat` 演示命令注入）；其余内置技能补 `allowed-tools` 限制检索工具范围。
- `GET /instructions?path=` 支持按当前打开文件查看生效的 AGENT.md，便于排查嵌套规则。
- Phase 3：Hooks（`.codehive/hooks.json` 的 pre_tool / post_tool，可阻止调用、回写附注，危险命令跳过）、自动记忆整理（阈值触发 + `/memory` 强制整理）、F 组 Agent Harness 可复现评测。
- 新增 `GET /memory` 与 `POST /memory/consolidate`；`/memory` 命令直接返回整理结果，不经过 LLM。
- 工具循环接入 hooks：pre_tool 阻断记 error 步骤，post_tool 附注写回工具结果；配置按 mtime 缓存。
- 补 `grep` 内置工具（工作区正则搜索，忽略目录、二进制与大小限制），子代理可用；Claude 风格的 `Grep` 现在映射到它。
- 工具循环收尾追加“只输出自然语言”提示，并清理 `<invoke>` / `<tool_call>` / `</s>` 泄漏；`sanitize_model_text` 有单测覆盖代码示例误伤。
- F 组首轮（6 题 × 2 次）：pass 10/12、path_recall 1.0、工具命中 1.0、平均 7 次工具调用 / 30.3s、malformed 0、stability 0.667；两处失败都是只写文件名导致的歧义引用。
- 引用校验增强：唯一后缀匹配（`app/mcp/registry.py` → `backend/app/mcp/registry.py`）、索引外文件按工作区实际行数核对；歧义路径仍判未核实。
- 引用规则收紧：系统提示、收尾提示、子代理与内置技能统一要求“相对工作区根的完整路径”；校验器不再做后缀/文件名补全，短路径直接记未核实。
- F 组复测（`2026-10-31-F-harness-strict`）：pass 11/12（0.9167）、unverified 6→3、stability 0.667→0.833；唯一失败仍是同一题另一轮退化成短路径。
- 引用自动补全：保存前把唯一后缀匹配的短路径（`index_service.py`）替换为完整相对路径，歧义路径保持原样并继续记未核实；`done` 事件带最终 content，前端替换流式文本。
- F 组复测（`2026-10-31-F-harness-autofix`）：pass 12/12、stability 1.0、unverified 0，12 次回答中 2 次触发补全；平均耗时受 LLM 波动升到 73s。
- 源代码管理：状态短码加图例与 tooltip（M/A/D/R/??），点击改动文件打开 Monaco 并排 diff（HEAD ↔ 工作区），支持未跟踪、删除、重命名与二进制；新增 GET /workspaces/{id}/git/diff。
- AI 面板新增设置入口与上下文用量：标题栏显示估算百分比，弹窗按 Messages / 检索上下文 / 系统工具 / MCP 工具 / 系统提示 / 项目规则 / 记忆 / 当前问题 / 剩余空间拆分，数据随每次回答落库。
- 设置改为左导航 + 右详情的弹窗（工作区、外观、模型与服务、技能、MCP、归档会话、知识库、关于）；左下角齿轮与 AI 面板的设置按钮打开同一套内容，/settings 深链仍可用。
- 设置里支持新建/上传 SKILL.md，以及新增/删除 MCP 服务器（写入 .codehive/mcp.json）。
- 会话归档：历史列表每个会话可归档，归档后在设置里恢复或删除；后端只允许删除已归档会话。
- 技能详情：/ 菜单每项右侧的箭头打开详情弹窗（描述、允许工具、路径、正文），设置页也能查看。
- 顶栏布局开关顺序调整，AI 助手按钮移到最右侧。
- 新增 GitHub Actions CI（`.github/workflows/ci.yml`）：后端 `uv sync --frozen` + pytest（自带 pgvector/Redis 服务容器），前端 `npm ci` + typecheck + Vitest + build。
- 前端引入 Vitest + Testing Library + jsdom，补了 19 个测试：Markdown 安全渲染、Modal、SCM 面板（M/?? 图例与点击打开 diff）、上下文用量明细、语言映射工具；上下文用量拆成独立组件 `ContextBreakdown`。
- F 组数据集扩到 v0.2（12 题，新增上下文压缩/hooks/记忆/引用校验/git diff/设置界面），12 题 × 3 次共 36 次运行：pass 35/36（0.9722）、path_recall 1.0、unverified 0、stability 0.9167；唯一失败是一次 18 次工具调用超预算。
- 收敛提示 harness-v2 + h-loop 预算 15→20，F 组 v3 复测：pass 仍 35/36，平均工具调用 6.67→5.83、耗时 30.1→29.0s；h-loop 三轮全过，但 h-cite 一次 0 工具调用写出不存在的引用，说明下一步要要求引用前 read_file 核对。
- 引用核对规则 harness-v3/v4：v4 因提示词示例路径被模型复述 + 一次过程性回答降到 34/36；v5 去掉示例、补充“信息不足直接说明缺什么”，12 题 × 3 次全过（pass 1.0、unverified 0、stability 1.0、平均 5.67 次工具调用）。

### 2026-11-02 · 文档对齐

- 新增 `docs/17-remaining-work.md`：把审计出的剩余工作按“答辩收尾 / 文档 / 功能 / 工程化 /
  Harness 边界 / 死代码”分类，带优先级与验收点。
- `docs/00` 状态表从 Phase 0 更新到当前（索引、多智能体、沙箱、A–F 评测、Harness、CI 均已完成），
  文档地图补上 14–17。
- `docs/11` 修正“测试生成（D 组）尚未实现”和已删除的 Overview / AI Workspace 页面名，
  新增 §5.1 可选加分演示（设置弹窗、技能/MCP、上下文用量、git diff、F 组结果）。
- `docs/13` 更新 T304 与索引 worker 的旧结论。
- 答辩准备：新增 `docs/18-rubric-spotcheck.md`（3 道边界题 × 3 臂的机器分、证据、人工打分栏）与 `docs/19-demo-checklist.md`（演示前/中/后检查与故障兜底），模板 `benchmarks/results/human_spotcheck.csv`。
- 功能补齐：技能支持编辑/改名/删除（PATCH/DELETE /skills），设置里可操作；MCP 支持编辑与“调用需确认”开关（PATCH /mcp/servers，env 留空保留）；会话支持重命名与标题搜索/分页（PATCH /conversations + q/limit/offset），AI 历史面板加搜索与加载更多。
- 聊天支持重新生成与编辑重发：`regenerate` 复用最后一条用户消息并替换尾部回答；`edit_message_id` 更新用户消息并删除其后消息；前端消息列表同步截断。
- 编辑器可编辑并保存：Monaco `readOnly` 可配置，Ctrl+S / 保存按钮调用 `PUT /file`，沿用路径守卫并拒绝 `.env`、二进制与超大内容。
- Agent diff 重新应用：`POST /agent-runs/{id}/apply` 把未落盘的 patch 写回工作区，Run 详情增加“应用改动”与已落盘文件的编辑器跳转。
- 全局记忆整理：`consolidate_all` 同时处理项目与 `~/.codehive/memory.md`，`/memory` 与设置接口都返回两边结果。
- 工程化 D 系列：请求日志中间件（X-Request-ID、慢请求/错误 INFO、其余 DEBUG）；CodeViewer/DiffViewer 改懒加载，代码页 chunk 3.69 MB → 6.76 KB；新增 backend/frontend Dockerfile、nginx 反代与 docker-compose.app.yml。
- D 系列收尾：可选 API Token 鉴权（后端中间件 + 前端本地令牌/401 弹窗 + 设置项）；
  Alembic 基线迁移（pgvector + HNSW）与 `alembic check` 通过；Playwright 两条 e2e（mock API）并接入 CI。
- E/F 收尾：工具步骤与任务清单随消息落库（刷新可恢复）；工具/子代理轮次改为配置项；归档会话支持按 30 天清理；删除未使用的 index_worker。
- D3b：启动迁移改由 Alembic 接管（`app/core/migrations.py`），空库 upgrade、老库自动 stamp；`init_db` 不再 create_all，启动时的幂等 light migration 已移除；空库与老库两条路径均实测。
- 参考 JetBrains ThinkRail 的工作台设计：回答底部加紧凑摘要（步数/工具/引用/耗时），输入框底部显示模型与上下文占比，顶栏显示分支与改动数；分析文档见 docs/20。
- `docs/20` 升到 v0.3：按 2880×1800 截图补充视觉/布局/对话呈现分析（Agent 主列、字号基准、整宽用户卡、Diff 折叠/Inline、注意力信号、运行上下文条），新增 19 项页面级落地清单与 3–5 分钟演示脚本 v2。
- 演示模式：顶栏 Presentation 图标 + `Ctrl+Alt+P` 切换，`data-presentation` + 1.12× 缩放、隐藏次要状态信息、`localStorage` 持久化；补 store 单测与 Playwright e2e。
- AI 面板新增计划条与工作区改动条：计划条取最近一条带 todos 的消息（进度/当前项/展开清单），改动条取 git status（点击打开 diff）；补组件单测与 e2e。
- Diff 视图新增 Split/Inline 切换与“折叠未改行”（Monaco `hideUnchangedRegions`，3 行上下文），偏好写入 `localStorage`；补 store 单测与 e2e。
- 活动栏新增 Attention 收件箱：聚合待审批运行、近 7 天失败运行 / 测试与最近一次失败索引，徽标计数、分组弹层、直达 Run / Tests / 知识库；补 e2e。
- 文件树接入 git 标记：文件显示 M/A/D/??/UU 短码，目录显示聚合圆点（冲突/删除 > 新增 > 修改），与 SCM 共用 `gitStatus` 并每 15s 刷新；补单测与 e2e。
- AI 面板新增 Focus 评审布局：隐藏侧栏/底栏、AI 面板 520–560px、主区自动切到改动文件 Diff，`Esc` 或再次点击退出并恢复布局与路由；补 e2e。
- Diff 选区 → AI：modified 侧选区后显示“问 AI”浮动按钮，插入 `path:line` + fenced code 到 AI 输入框并自动打开面板，不自动发送；补 e2e。
- 语义字号：新增 `--text-ui/meta/micro/tiny` 与三档字号（紧凑 11/10/9/8.5、标准 12/11/10/9、舒适 13/11.5/10.5/9.5），设置 → 外观可切换，默认紧凑；根字号 13/16/17px 同步缩放 rem 间距与标题，AI 面板在紧凑档保留标准字号。
- Diff hunk 评论：modified 侧选区后可添加评论，评论本地持久化并在 Monaco gutter 标记；Diff 头部计数 + 右侧评论抽屉，支持删除与单条/全部发送到会话；补 store 单测与 e2e。
- SCM 视图新增 `List | Tree`、每文件 `+/-` 与对比基准（工作区 / HEAD / `origin/HEAD`）；后端 `git status` / `git diff` 支持 base，扫描 numstat 与未跟踪行数；补后端测试与 e2e。
- AI 面板新增会话标签：最近打开的会话可切换/关闭/新建，切换保留输入草稿与滚动位置，未读会话显示圆点；回答生成中禁止切换，补 e2e。
- AI 面板把审批/提问改为内联卡片：不再全屏遮罩，处理后的问答写入本地互动记录，按会话展示，刷新/切换标签仍可见；补 store 单测与 e2e。
- 新增只读文档视图：活动栏“文档”入口，按进入上下文/项目文档分组列出 `AGENT.md`、memory、README、SPEC、`docs/*.md`；Markdown 默认只读预览，可切源码，文件头标注上下文。
- 新增 `Ctrl+Shift+P` 命令面板：新建会话、设置/文档/测试、重建索引、应用最近 Agent Diff（确认）、切换布局/主题、最近会话/运行/工作区跳转；补 e2e。
- AI 面板新增可折叠“运行”条：子代理、后台命令与运行中测试、启用的 MCP 服务器和工具名；数据来自 `messages.steps` 与 tests/mcp 查询，补 e2e。

### 2026-11-02 · 代码图谱 M1–M4

- M1：`relations.meta` 写入调用点 `line/col`、`origin/confidence` 与合并后的 `sites`；`file_imports`
  新增 `module/local_name`，索引收尾做两遍 import 解析并回填 `target_file_id`；查询侧新增有界
  freshness 检查，过期文件在 `search_code` / `explore_code` 输出顶部提示。
- M2：新增 `kb/graph.py` 与 `kb/explore.py`，注册 `explore_code` 单工具，一次返回带行号源码、
  调用路径、影响面与未解析引用；系统提示明确“explore 返回源码视为已读”，工具结果上限放宽到 30k 字符。
- M3：新增 `kb/insights.py`（文件图、子系统、god nodes、入口点、导入环），写入
  `IndexJob.stats["insights"]`；新增 `GET /workspaces/{id}/map`、聊天 repo map 注入与前端 Code Map 页面。
- M4：新增 `affected_service` 与 `POST /workspaces/{id}/affected-tests`；change 流水线在 Tester 前
  计算受影响测试并收窄沙箱 target，收不窄回退全量；Run Detail 展示影响测试与 target。
- 真实索引验证：CodeHive 全量重建 210 文件 / 1900 符号 / 6684 关系，耗时约 12.7s；
  import 解析 1003 resolved / 9 ambiguous / 920 unresolved；情报 12 个子系统、20 个 god nodes、
  20 个入口点、2 个导入环；`/map` HTTP 200。
- 发现并修复：仓库根下多一层源码根（`backend/`）时，源码里的 `from app...` 与索引里的
  `backend.app...` 对不上，首次重建 import resolved 为 0。`_module_keys` 现在同时登记完整模块名
  与去掉前导段的后缀，重建后 resolved 1003。旧索引任务曾卡在 embedding 阶段，已标记 failed
  后重建；旧快照仍保留。

## 2026-11-03 逐轮 changed_files：用工作区快照拿真实数据

- **现象**：ThinkRail 每条回答下有 `N files changed` 与文件 chip；CodeHive 的聊天工具是
  只读的，既没有聊天写文件的记录，也没有把 AgentRun 关联到具体一轮消息，直接拿
  `git status` 会把用户之前就有的未提交改动冒充成“本轮改动”。
- **根因**：缺少“这一轮开始/结束时工作区是什么样”的基线，`messages.steps` 只能看到
  读文件与检索，不能判断文件内容是否真的变了。
- **解决**：`git_service.worktree_snapshot` 用 `git status --porcelain=v1 -z
  --untracked-files=all` 记录未提交文件的状态与 mtime/size，并记录 HEAD；
  `prepare_chat` 在任何技能命令/记忆写入之前拍快照，回答落库前再拍一次，
  `changes_since` 只返回新增、状态变化、mtime/size 变化的文件，HEAD 变化时补
  `git diff --name-status` 的提交区间。结果写入 `messages.changed_files`，
  `MessageOut`、流式 `done` 与非流式响应都带上；前端在回答下方渲染 chip，点击打开
  主区 Diff，记忆提取也改用这批真实路径。无基线时返回空列表，不把整棵脏工作区算进来。
- **验证**：`backend/tests/test_git_diff.py` 16 passed（新增修改/新增/删除、脏文件不计入、
  重命名、本轮提交、无基线、非 git 目录）；前端 typecheck、40 个 Vitest、Playwright
  `shows files changed during a turn and opens the diff` 通过；Playwright 全量 17 条通过。
- **相关文件**：`backend/app/services/git_service.py`、`backend/app/services/chat_service.py`、
  `backend/app/models/chat.py`、`backend/app/schemas/chat.py`、
  `backend/alembic/versions/9f2b6c4d8a10_add_message_changed_files.py`、
  `backend/app/agents/memory_extract.py`、`frontend/src/features/chat/AiPanel.tsx`、
  `frontend/src/features/chat/useChatSession.ts`

## 2026-11-03 AgentRun 的 patch.files 接入会话

- **现象**：逐轮 `changed_files` 只覆盖“本轮工作区快照”，AgentRun 产出但尚未应用的
  patch 文件看不到；RunsPage 发起的运行没有会话归属，也没有从会话发起运行的入口。
- **根因**：`AgentRun` 虽有 `conversation_id`，但创建运行时不写消息，`messages` 接口
  也不关联运行；聊天输入框只能问答，不能提交变更运行。
- **解决**：`AgentRunCreate` 增加 `attach_conversation`；`create_run` 校验或新建会话，
  写入一条带 `agent_run_id` 的助手消息；`list_messages` 按消息的 `agent_run_id`
  批量查询运行，从 `result.patch.diff` 解析 A/M/D 状态并填入 `changed_files` 与
  `run_status`。聊天输入框新增“运行”按钮；前端对 pending / running /
  waiting_approval 的运行每 4 秒刷新消息，运行消息顶部显示状态与“运行详情”，文件
  chip 跳 Run 详情（未应用的 patch 不在工作区 Diff 里，避免误导）。
- **验证**：`tests/test_chat_runs.py` 2 个集成测试（会话/消息创建、patch 状态富化）、
  `tests/test_patch.py` 新增 `diff_file_changes` 的 A/M/D 与越界路径测试；前端
  typecheck、40 个 Vitest、18 条 Playwright 全通过，生产构建通过。
- **相关文件**：`backend/app/api/agents.py`、`backend/app/services/chat_service.py`、
  `backend/app/kb/patch.py`、`backend/app/schemas/agent.py`、
  `backend/app/schemas/chat.py`、`frontend/src/features/chat/AiPanel.tsx`、
  `frontend/src/features/chat/useChatSession.ts`、`frontend/e2e/workbench.spec.ts`

## 2026-11-03 整宽用户卡与折叠步骤摘要

- **现象**：AI 面板只有 360px，右对齐气泡把长 prompt 压成 6–8 行窄条；每条回答
  的工具步骤又全部铺成 chip，步骤一多就挤占正文。
- **根因**：用户消息用 `max-w-[88%]` 的右侧气泡；步骤区没有折叠状态，页脚又重复展示
  一次步数统计。
- **解决**：用户消息改为整宽卡片（左侧 2px accent 边、顶部“你”标签、右上角编辑），
  不再限制宽度；助手步骤改为一行摘要按钮（`N 步 · 工具 ×次数`），点击展开工具、
  参数、结果摘要与状态图标，运行中显示 spinner；页脚只保留引用 / 文件 / 耗时，
  避免和步骤摘要重复。
- **验证**：typecheck、40 个 Vitest、新增 Playwright
  `collapses and expands message step details` 与用户卡断言通过；18 条 e2e 与生产
  构建全过。
- **相关文件**：`frontend/src/features/chat/AiPanel.tsx`、`frontend/src/i18n/messages.ts`、
  `frontend/e2e/workbench.spec.ts`

## 2026-11-03 独立代码字号（12–16px）

- **现象**：Monaco 字号只能跟随界面三档预设（12/12.5/13），演示或高分屏下想单独
  放大代码，但不想把整个工作台字号一起放大。
- **根因**：`typeScale` 只有界面档位，`CodeViewer` / `DiffViewer` 直接从档位推导
  fontSize 与 lineHeight，没有独立覆盖值。
- **解决**：`typeScale` store 增加 `codeFontSize: number | null`（null 表示跟随档位）
  与 `codeFontMetrics`：默认取 12/12.5/13，覆盖值按 0.5 步进夹在 12–16，行高按
  字号 ×1.68 计算。设置 → 外观新增滑杆、“跟随界面字号”复选框和一行代码预览；
  `CodeViewer` / `DiffViewer` 改用 `useCodeFontMetrics()`，覆盖值持久化到
  `localStorage` 的 `codehive-code-font-size`。
- **验证**：新增 store 单测（档位/覆盖/夹取/清除）与 Playwright
  `sets and persists the code font size`（默认禁用滑杆、取消跟随后设 14px、
  检查 Monaco `.view-lines` 计算字号、刷新后保留）；前端 typecheck、42 个 Vitest、
  20 条 Playwright 与生产构建全过。
- **相关文件**：`frontend/src/store/typeScale.ts`、`frontend/src/features/settings/SettingsDialog.tsx`、
  `frontend/src/components/code/CodeViewer.tsx`、`frontend/src/components/code/DiffViewer.tsx`、
  `frontend/e2e/workbench.spec.ts`

## 2026-11-03 PaneHeader 统一面板标题栏

- **现象**：侧栏、AI 面板、底部面板各自复制标题栏结构，高度（36/32px）、内边距、
  图标按钮 hover 与 segmented 样式都不一致；文件/大纲切换只是两个文字按钮，
  没有统一的选中态。
- **根因**：缺少共享的 pane header 组件，每加一个面板就再写一遍 header 和按钮。
- **解决**：新增 `components/ui/PaneHeader.tsx`：36px 高、1px 下边框，支持标题 / 计数 /
  可选 segmented / `meta` / 右侧图标操作；新增 `PaneHeaderButton` 统一图标按钮，
  `title` 与 `aria-label` 可分离。SidePanel（文件/大纲）、AiPanel（上下文/评审/历史/
  设置/新建/关闭）、BottomPanel（测试输出）全部改用；segmented 统一 24px 高、
  1px 边框、选中 `bg-white/[0.06]`。
- **验证**：新增 `PaneHeader` 组件单测（标题/计数/meta/操作、segmented 切换、
  aria-label 覆盖）；前端 typecheck、45 个 Vitest、20 条 Playwright 与生产构建全过。
- **相关文件**：`frontend/src/components/ui/PaneHeader.tsx`、
  `frontend/src/components/layout/SidePanel.tsx`、`frontend/src/components/layout/BottomPanel.tsx`、
  `frontend/src/features/chat/AiPanel.tsx`、`frontend/src/components/ui/PaneHeader.test.tsx`

## 2026-11-03 圆角与等宽数字收口

- **现象**：`.panel` 用 14px 圆角，工作台面板用 `rounded-xl`（12px），设置/运行/指标页
  与主工作台的卡片圆角不一致；统计数字刷新时（如耗时、计数）会因为字形宽度变化抖动。
- **根因**：圆角散落在 utility 与 Tailwind 类里，没有统一基准；等宽字体只保证字符宽度，
  数字默认仍不是 tabular 字形。
- **解决**：`.panel` 圆角改为 12px，与工作台 `rounded-xl` 对齐；`.font-mono` 与
  `.mono-label` 加 `font-variant-numeric: tabular-nums`，覆盖统计卡、耗时、行号与计数。
- **验证**：Playwright 工作台用例新增 `.panel` 计算圆角 12px、`.font-mono` 计算
  `font-variant-numeric: tabular-nums` 断言；前端 typecheck、45 个 Vitest、20 条
  Playwright 与生产构建全过。
- **相关文件**：`frontend/src/styles/index.css`、`frontend/e2e/workbench.spec.ts`

## 2026-11-03 回答生成中排队下一条消息

- **现象**：回答流式生成时输入框被禁用，只能点“停止”；想追问只能等当前回答结束再输入，
  长回答或多轮任务时体验被打断。
- **根因**：`pending` 同时控制输入框禁用与发送短路，没有“本轮结束后再发”的队列。
- **解决**：`useChatSession` 增加本地队列：pending 时 `send()` 把消息入队并清空输入；
  pending 变 false 的 effect 自动取下一条发送。队列项带 workspaceId，换工作区/停止/
  切换会话时清空，避免串会话。输入框在 pending 时保持可编辑，按钮变为“停止 + 排队”，
  输入框上方列出排队消息，可单条移除。真正的“插话”到执行中的工具循环仍未做。
- **验证**：新增 Playwright `queues a message while an answer is streaming`：延迟首轮
  SSE，输入第二条并排队，断言队列项出现、首轮结束后自动发出第二条、队列清空；
  前端 typecheck、45 个 Vitest、21 条 Playwright 与生产构建全过。
- **相关文件**：`frontend/src/features/chat/useChatSession.ts`、
  `frontend/src/features/chat/AiPanel.tsx`、`frontend/src/i18n/messages.ts`、
  `frontend/e2e/workbench.spec.ts`

## 2026-11-03 代码主区与评论抽屉接入 PaneHeader

- **现象**：`PaneHeader` 已覆盖侧栏/AI/底部面板，但代码主区的面包屑标题栏和 Diff
  评论抽屉仍是手写 header，高度与内边距和其余面板不一致。
- **根因**：主区标题栏同时有图标、面包屑、Diff/文档切换与保存等操作，最初没有抽
  统一容器；评论抽屉只用了简单标题 + 关闭按钮。
- **解决**：主区标题栏改为 `PaneHeader`：图标走 `icon`，面包屑走 `meta`，原有
  Diff/文档操作原样放进 `actions`；评论抽屉改用 `icon + title + count + actions`，
  关闭按钮走 `PaneHeaderButton`。
- **验证**：typecheck 与 Diff 切换、Diff 选区、hunk 评论、只读文档 4 条相关 e2e 通过。
- **相关文件**：`frontend/src/features/explorer/CodeExplorerPage.tsx`

## 2026-11-03 运行中插话（工具循环下一轮注入）

- **现象**：排队只能等当前回答结束；用户发现模型走错方向时，无法在工具循环中途
  追加“先看 app.py”“不要改测试”之类的约束。
- **根因**：聊天是单向 SSE，没有反向通道；工具循环每轮只读 `messages`，不接受
  运行期新增的用户消息。
- **解决**：新增进程内 `interjections` 注册表（每个会话一个队列 + `accepting` 标志）。
  `stream_answer` 注册/清理；`_run_tool_loop` 每轮模型调用前、以及模型给出最终
  回答前 drain 队列，把插话作为 user 消息追加到上下文，并产生 `interjection` step。
  `POST /chat/interject` 校验会话、入队并落库 user 消息；没有活跃工具循环时返回
  409。前端 pending 时新增“插话”按钮：成功则把消息插到流式占位消息之前，失败
  自动回退到排队。
- **验证**：`tests/test_interjections.py` 覆盖 accepting 门控、drain、消息构造；
  `test_chat_runs.py` 覆盖插话落库、无流 409、空白内容 400；新增 Playwright
  `interjects a message while an answer is streaming`；后端全量、前端 typecheck、
  45 个 Vitest、22 条 Playwright 与构建全过。
- **相关文件**：`backend/app/agents/interjections.py`、`backend/app/services/chat_service.py`、
  `backend/app/api/chat.py`、`backend/app/schemas/chat.py`、
  `frontend/src/features/chat/useChatSession.ts`、`frontend/src/features/chat/AiPanel.tsx`、
  `frontend/src/lib/api.ts`、`frontend/e2e/workbench.spec.ts`

## 2026-11-03 Run 详情 SPEC 图

- **现象**：Run 详情已有 Spec 卡片，但目标、验收、文件、评审重点、约束混在一段
  文本里，演示时很难一眼看出“这次要改什么、怎么验收、看哪些文件”。
- **根因**：Spec 只有纯文本渲染，没有把 `run.result.spec` 的结构关系可视化。
- **解决**：新增 `SpecGraph`，用纵向节点图串联目标 → 验收（行为 + 测试）→
  涉及文件（新建/修改/测试）→ 评审重点（输入 → 期望）→ 约束/非目标；空 section
  自动省略，头部显示 `N 验收 · N 文件 · N 评审点`，替换 RunDetailPage 原 Spec 卡片。
- **验证**：新增 `SpecGraph.test.tsx`（完整渲染、空 section、hasSpecContent）；
  Playwright run-detail 用例断言 Spec 图与验收项可见；前端 typecheck、47 个
  Vitest、22 条 Playwright 与生产构建全过。
- **相关文件**：`frontend/src/features/runs/SpecGraph.tsx`、
  `frontend/src/features/runs/SpecGraph.test.tsx`、
  `frontend/src/features/runs/RunDetailPage.tsx`、`frontend/src/i18n/messages.ts`

## 2026-11-03 任务 worktree 生命周期

- **现象**：ThinkRail 的每个任务可以开独立 worktree，CodeHive 只有单一工作区；
  多任务并行时会互相污染未提交改动。
- **根因**：没有 worktree 管理服务、API 与 UI；git 操作只覆盖 status/diff。
- **解决**：`git_service` 新增 `list_worktrees` / `create_worktree` /
  `remove_worktree`：在 `WORKTREE_ROOT`（默认 `D:/CodeHiveWorkspaces/worktrees`）
  下创建 `codehive/<name>-<id>` 分支的 worktree，名称做 slug 与正则校验，移除路径
  必须位于管理目录且不能是主工作区；移除用 `--force` 丢弃未提交改动、保留分支。
  API 增加 `GET/POST/DELETE /workspaces/{id}/worktrees`；SCM 视图新增工作树区，
  支持列表、创建、复制路径、确认移除。
- **验证**：`tests/test_worktrees.py` 覆盖创建/列表/移除、脏 worktree 的 force
  门控、非法名称/路径、非 git 目录；新增 Playwright `lists and creates worktrees
  in SCM`；后端全量、前端 typecheck、47 个 Vitest、23 条 Playwright 与构建全过。
- **相关文件**：`backend/app/services/git_service.py`、`backend/app/api/workspaces.py`、
  `backend/app/schemas/git.py`、`backend/app/core/config.py`、
  `frontend/src/components/layout/SidePanel.tsx`、`frontend/src/lib/api.ts`、
  `frontend/src/lib/types.ts`、`frontend/e2e/workbench.spec.ts`

## 2026-11-03 PR 草稿与 gh 创建

- **现象**：Run 详情能看 patch 和测试，但要把改动交付成 PR 仍要手工复制 goal、测试
  结果和文件列表；ThinkRail 的 PR/CI 集成一直是暂缓项。
- **根因**：没有从 AgentRun 生成 PR 描述的服务，也没有调用 GitHub CLI 的入口。
- **解决**：新增 `pr_service`：从 `run.result.spec/patch/test_report/review` 生成标题与
  Markdown 正文，读取当前分支、默认基准与 origin；`GET /agent-runs/{id}/pr-draft`
  返回草稿与 `can_create/note`，`POST /agent-runs/{id}/pr` 在确认后调用
  `gh pr create`（可选 `--draft`）。不自动 push / merge；要求 patch 已应用、分支已
  提交并推送、gh 已登录。Run 详情新增 PR 面板：预览、复制标题/正文、编辑后创建，
  创建成功显示 PR 链接。
- **验证**：`tests/test_pr.py` 覆盖标题/正文生成、草稿的 git 元数据、gh URL 解析、
  未应用/无 patch 的拒绝；Playwright run-detail 用例断言 PR 草稿与“创建 PR”按钮；
  后端全量、前端 typecheck、47 个 Vitest、23 条 Playwright 与构建全过。
- **相关文件**：`backend/app/services/pr_service.py`、`backend/app/api/agents.py`、
  `backend/app/schemas/agent.py`、`frontend/src/features/runs/PrPanel.tsx`、
  `frontend/src/features/runs/RunDetailPage.tsx`、`frontend/src/lib/api.ts`、
  `frontend/e2e/workbench.spec.ts`

## 2026-11-03 worktree 打开为工作区

- **现象**：worktree 只能在 SCM 里创建/复制路径，想在任务 worktree 里跑 AgentRun
  还得手工去“管理工作区”添加路径；而且默认 `WORKSPACE_ROOTS` 不包含 worktree 根目录，
  本地添加会被路径守卫拒绝。
- **根因**：worktree 路径是 CodeHive 管理的目录，但没有注册成 Workspace 的入口；
  AgentRun/索引都依赖 workspace_id。
- **解决**：新增 `workspace_service.open_worktree` 与
  `POST /workspaces/{id}/worktrees/open`：校验路径在 `WORKTREE_ROOT` 下、扫描语言，
  已注册则直接返回，否则创建普通 Workspace 行；SCM 工作树行新增“打开为工作区”，
  打开后自动排队建索引并跳转，之后可按普通工作区跑 AgentRun。
- **验证**：`tests/test_worktree_workspace.py` 覆盖注册、幂等与非法路径；
  Playwright worktree 用例断言打开请求与跳转；后端全量、前端 typecheck、47 个
  Vitest、23 条 Playwright 与构建全过。
- **相关文件**：`backend/app/services/workspace_service.py`、
  `backend/app/api/workspaces.py`、`backend/tests/test_worktree_workspace.py`、
  `frontend/src/components/layout/SidePanel.tsx`、`frontend/src/lib/api.ts`、
  `frontend/e2e/workbench.spec.ts`

## 2026-11-03 PR 链接持久化与 CI 检查状态

- **现象**：PR 创建成功后只在当前会话显示链接，刷新 Run 详情就丢；CI 状态完全看不到。
- **根因**：创建结果没有写回 `run.result`；也没有读取 `gh pr checks` 的服务与面板。
- **解决**：`create_pr` 成功后把 `{url, number, branch}` 写入 `run.result.pr`，草稿
  返回 `pr_url/pr_number`；新增 `pr_service.get_pr_checks` 与
  `GET /agent-runs/{id}/checks`，用 `gh pr checks <url> --json` 解析 name/state/link
  等字段，映射 completed / in_progress 与 success / failure。PR 面板新增 CI 区：
  成功/失败/进行中图标与颜色、检查链接、20 秒轮询和手动刷新；没有 PR 或未登录时
  显示说明。
- **验证**：`tests/test_pr.py` 新增 CI JSON 解析、草稿携带 PR URL、无 PR 时不可用；
  Playwright run-detail 用例断言 PR 草稿、CI 区与 pytest 检查；后端全量、前端
  typecheck、47 个 Vitest、23 条 Playwright 与构建全过。
- **相关文件**：`backend/app/services/pr_service.py`、`backend/app/api/agents.py`、
  `backend/app/schemas/agent.py`、`frontend/src/features/runs/PrPanel.tsx`、
  `frontend/src/lib/api.ts`、`frontend/src/lib/types.ts`、
  `frontend/e2e/workbench.spec.ts`

## 2026-11-03 真实 GitHub PR/CI 验证

- **现象**：`gh pr create` / `gh pr checks` 只有单测和 mock e2e，无法确认真实 GitHub
  仓库上的行为；第一次在临时浅克隆里创建 PR 时 gh 报
  `you must first push the current branch to a remote, or use the --head flag`，
  但分支其实已经 push 并设置了 upstream。
- **根因**：浅克隆/未完整 fetch 的场景下 `gh pr create` 不能可靠推断当前 head
  分支；只靠 upstream 不够。
- **解决**：创建 PR 时显式传 `--head <branch>`，并把参数组装抽成
  `build_pr_create_args` 加回归测试。随后在私有仓库 `lyf0se/CodeHive` 的临时分支
  `codehive/pr-smoke-20261103` 上真实创建 PR #1，轮询到 `Backend tests` 和
  `Frontend checks` 两个 job 均 success；验证后已关闭 PR、删除分支并清理临时克隆。
- **验证**：PR #1 状态 CLOSED，两个检查 success；`tests/test_pr.py` 8 项通过；
  后端全量、前端 typecheck / 47 Vitest / 23 Playwright / 构建全过。
- **相关文件**：`backend/app/services/pr_service.py`、`backend/tests/test_pr.py`

## 2026-11-03 队列持久化与 worktree 运行位置

- **现象**：刷新页面后排队消息丢失；新建 AgentRun 只能在主工作区，想在 worktree
  里跑任务必须先手动“打开为工作区”再切换。
- **根因**：队列只存在组件 state；RunsPage 的创建表单没有 worktree 选择，createRun
  固定用当前 workspace_id。
- **解决**：新增 `chatQueue` 存储，按“工作区 + 会话”把队列写入 `localStorage`，
  刷新/打开同一会话时恢复并自动发送，停止时清空当前会话队列；队列 key 区分
  `__new__` 与会话 id，避免串会话。RunsPage 新建运行增加“运行位置”选择：选中受
  管理 worktree 时先调用 `openWorktree` 注册/复用工作区，再在新工作区创建 AgentRun
  并跳转。
- **验证**：新增 `chatQueue` 单测；Playwright 新增
  `keeps a queued message across a reload` 与 `starts a run in a worktree`；
  前端 typecheck、52 个 Vitest、25 条 Playwright 与构建全过。
- **相关文件**：`frontend/src/features/chat/chatQueue.ts`、
  `frontend/src/features/chat/useChatSession.ts`、`frontend/src/features/runs/RunsPage.tsx`、
  `frontend/e2e/workbench.spec.ts`

## 2026-11-03 底部面板改为终端

- **现象**：底部面板只显示最近一次测试输出，无法在工作区里直接跑命令；测试输出在
  Test Lab 已经能看到，面板里重复且默认占位。
- **解决**：新增 `console_service` 与 `GET /console`、`POST /console/stream` 接口，
  用系统默认 shell（Windows 优先 PowerShell 7 → Windows PowerShell → cmd）在工作区内
  流式执行命令；支持 `cd` 切换目录（限制在工作区内）、超时 `taskkill` 终止、按块
  解码 UTF-8 / OEM 输出。底部面板改为“终端”：本地标签页、+/×/下拉菜单、
  `PowerShell 7.6.9` 版本行、`PS <cwd>>` 提示、命令历史、`Ctrl+L` 清空与停止按钮；
  删除“测试输出”标签。
- **验证**：真实环境执行 `Write-Output 你好`、`cd backend`、1 秒超时 kill；后端
  单测、前端 typecheck / 58 Vitest / Playwright / 生产构建全过。
- **相关文件**：`backend/app/services/console_service.py`、`backend/app/api/console.py`、
  `backend/app/schemas/console.py`、`frontend/src/features/console/consoleStore.ts`、
  `frontend/src/components/layout/BottomPanel.tsx`

## 2026-11-03 输入框改版与访问权限模式

- **现象**：聊天输入框是功能按钮堆叠的窄条，没有访问权限的概念；MCP 工具默认一律
  弹窗，危险技能命令也总是打断。
- **解决**：输入框改为圆角卡片：`+` 技能菜单、访问权限 pill、上下文环、模型设置入口、
  运行与圆形发送按钮。新增三种权限：请求批准（所有 MCP 工具弹窗）、帮我批准
  （只对非只读工具弹窗，工具名按 `server__tool` 取后半段前缀判断）、完全访问
  （不再弹窗，危险技能命令直接执行）。选择完全访问先弹出确认框，取消不改状态；
  模式存 `localStorage` 并随聊天请求发送 `approval_mode`。
- **验证**：新增 `ApprovalModeControl` 单测（立即切换 / 完全访问需确认 / 确认后生效）、
  后端 `test_approval_mode.py`（ask / auto / full 策略与只读前缀）、Playwright
  `requires confirmation before enabling full access`；前端 61 个 Vitest、27 条
  Playwright、后端全量、生产构建全过。
- **相关文件**：`frontend/src/features/chat/ApprovalModeControl.tsx`、
  `frontend/src/store/approvalMode.ts`、`frontend/src/features/chat/AiPanel.tsx`、
  `backend/app/services/chat_service.py`、`backend/app/schemas/chat.py`

## 2026-11-03 改动与运行收进状态卡片

- **现象**：AI 面板标题下方常驻“工作区改动”条和“运行”条，占用会话高度；两者
  都是低频查看信息。
- **解决**：标题栏新增“状态”按钮，点开一张与 Environment 卡片同风格的弹层：工作区
  改动段显示分支与文件 chip，运行段显示子代理、后台命令/测试、MCP 与工具；两段
  可折叠，点文件 chip 打开 diff，点运行测试跳 Test Lab，点弹层外部关闭。常驻的
  ChangesStrip / RuntimeStrip 删除。
- **验证**：TurnContext 单测改为 StatusPopover（改动 chip 与运行项）、Playwright
  “shows the latest plan and workspace changes” 改为先打开状态卡片；前端全量
  Vitest、Playwright、typecheck 与构建全过。
- **相关文件**：`frontend/src/features/chat/TurnContext.tsx`、
  `frontend/src/features/chat/AiPanel.tsx`

## 2026-11-03 AI 面板标题与首页推荐

- **现象**：AI 面板标题固定为“AI 助手”；空状态只有三个固定问题，和工作区当前状态
  无关。
- **解决**：标题改为当前工作区名。空状态改成首页卡片：渐变标题区展示工作区名、
  当前分支、未提交改动数与索引状态；推荐问题按真实数据挑选（未提交改动 → 失败测试
  → 运行中测试 → 非主干分支 → 最近会话 → 通用问题），点击直接发送，最近会话项
  直接打开；无索引时禁用发送类推荐。推荐逻辑抽成 `buildChatSuggestions` 便于测试。
- **验证**：新增 `chatSuggestions` 单测（改动/分支优先、失败测试、最近会话、兜底）；
  Playwright 断言“推荐问题”与工作区标题；前端全量 Vitest、Playwright、typecheck、
  构建全过。
- **相关文件**：`frontend/src/features/chat/chatSuggestions.ts`、
  `frontend/src/features/chat/AiPanel.tsx`

## 2026-11-03 顶栏精简

- **现象**：顶栏是圆角卡片，带语言、索引状态、搜索入口，和工作区切换一起挤在一行，
  顶部还留了一圈外边距。
- **解决**：顶栏去掉卡片边框与圆角，上移到窗口最顶部并横跨整个宽度（左侧栏上方）；移除语言徽标、
  索引状态（含重建按钮）和“搜索代码 Ctrl+K”按钮，只保留工作区切换、分支 chip 与
  演示 / 侧栏 / 底栏 / AI 四个布局开关。`Ctrl+K` 检索和命令面板里的重建索引不受
  影响。
- 左侧活动栏与侧栏保持圆角卡片，位于顶栏下方；顶栏正中加入“搜索命令 / Ctrl+Shift+P”
  命令栏按钮，点击打开命令面板。
- **验证**：前端全量 Vitest、Playwright、typecheck 与构建全过；实际页面确认顶栏
  横跨全宽、不再有外框，四项文本不再显示，左侧圆角保留。
- **相关文件**：`frontend/src/components/layout/Topbar.tsx`、
  `frontend/src/components/layout/AppShell.tsx`
