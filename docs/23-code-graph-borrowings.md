# 23 · 代码知识图谱借鉴：Graphify 与 CodeGraph 对比及落地方案

> 版本：v0.1 · 2026-11-02
> 对象：
> - **Graphify-Labs/graphify** @ `32e5efe`（v0.9.100，Apache-2.0 / MIT）
> - **colbymchenry/codegraph** @ `f72c9d2`（v1.6.2，MIT）
> 目的：判断这两个“把代码变成知识图谱”的项目里，哪些值得 CodeHive 借鉴、哪些不该照搬，
> 并给出能落到当前代码结构里的实施顺序与验收口径。
> 上游：[05 · 代码知识库](05-code-knowledge-base.md)、[06 · 多智能体](06-multi-agent.md)；
> 下游：[09 · 评测](09-evaluation.md)、[17 · 剩余工作](17-remaining-work.md)。

## 1. 结论先行

1. **两个项目不是同一类产品。** Graphify 是“**建图 + 读图**”的分析工具，强调社区发现、god nodes、
   架构报告和交互式可视化；CodeGraph 是“**用图喂 agent**”的上下文引擎，强调一次调用返回
   源码、调用路径和影响面，让 agent 不再 grep/read 循环。
2. **CodeHive 现在缺的不是“建图”，而是“用图”。** 我们已经把符号/分块/关系落进 PostgreSQL，
   但图只作为检索的 1-hop 扩展通道；Agent 拿到的仍是 400 字符 preview，随后还要 `read_file`。
   这是当前工具调用数和上下文成本的主要来源。
3. **最高 ROI 的借鉴只有一个：CodeGraph 的 `codegraph_explore`。** 把检索、关系遍历、源码切片、
   影响面合并成**一个** `explore_code` 工具，返回带行号的原文，而不是摘要。
4. **第二高 ROI 的是 Graphify 的“图级情报”。** 社区划分、god nodes、入口点、导入环，
   做成仓库地图（repo map），既能让 Agent 先建立全局方向，也能直接变成前端演示亮点。
5. **不要照搬存储与语言矩阵。** 不换 Neo4j / SQLite / Rust kernel，不追 30+ 语言，
   不做 PDF/视频多模态。CodeHive 的差异化是**快照可复现 + 引用校验 + 多智能体 + 沙箱**，
   图能力应服务于这条主线，而不是另起一套基础设施。

## 2. 两个项目是什么

### 2.1 Graphify

Graphify 是一个“仓库 → 可查询知识图谱”的本地工具，形态是 Python 库 + 面向 Claude Code / Cursor /
Codex 等 20 多个助手的 skill，另有 MCP stdio / HTTP 服务和可选 Neo4j / FalkorDB 导出。

它的管道是：

```text
detect() → extract() → build() → cluster() → analyze() → report.generate() → export.to_*()
```

- **解析**：tree-sitter AST，覆盖约 40 种语言；代码解析完全本地、无 LLM。
- **语义抽取**：只对文档、PDF、图片、音视频做可选的模型辅助抽取；代码不走 LLM。
- **图模型**：节点是代码/文档/概念，边是 `calls / imports / implements / semantically_similar_to` 等。
- **边的可信度**：每条边标 `EXTRACTED`（源码里明确存在）/ `INFERRED`（解析推断）/
  `AMBIGUOUS`（不确定，报告里提示人工复核）。推断边还有 0.55–0.95 的离散 confidence。
- **社区发现**：Leiden（networkx Louvain 兜底）把图切成子系统；标签默认不依赖 LLM。
- **产物**：`graph.json`（networkx node-link）、`graph.html`（交互可视化）、
  `GRAPH_REPORT.md`（god nodes、意外连接、建议问题）、Markdown wiki（每个社区一篇）。
- **查询**：`graphify query / path / explain`，直接遍历 `graph.json`，**不用向量库**；
  返回带 token 预算的子图文本，路径置信度取“最弱一跳”。
- **增量**：SHA256 内容缓存、`--update`、watch、git hook。

一句话：**它把“代码结构 + 设计理由”变成一张可读、可走、可解释的图。**

### 2.2 CodeGraph

CodeGraph 是一个“给 AI coding agent 用的本地预索引代码图”，形态是 MCP server + CLI + 可嵌入库，
数据落在 `.codegraph/codegraph.db`（SQLite + FTS5），解析内核是 Rust + tree-sitter，
不支持平台时退回便携引擎。

它的主流程是：

```text
codegraph init   → 全量建图
codegraph index  → 全量重建
codegraph sync   → 增量同步
```

- **节点**：函数、类、方法、模块、路由等。
- **边**：calls、imports、inheritance、framework routes、cross-language bridge 等。
- **未解析引用**：`unresolved_refs` 表记录 pending/failed 的引用，增量同步时会对新符号重试。
- **调用面**：默认只暴露**一个** MCP 工具 `codegraph_explore`；其余 `node/search/callers/callees/
  impact/files/status` 默认隐藏，可用环境变量重新打开。
- **`explore` 的返回**：相关符号的**逐行源码**（按文件分组、带行号）、符号之间的调用路径
  （含动态分发跳转）、影响面摘要；文件视图与 Read 工具字节级对齐。
- **新鲜度**：原生文件监听 + 后台 daemon，写文件后约 1 秒同步；查询时对被引用文件做有界的
  mtime/hash 校验，过期文件在响应顶部打 staleness banner。
- **预算与去重**：输出有字符预算，按文件分配；同一会话内可对已发送的源码区间做去重
  （返回“前文已发送”的回指，而不是重复整段源码）。
- **影响分析**：`codegraph impact`（符号影响面）、`codegraph affected`（改动文件 → 受影响测试）、
  `codegraph cycles`（循环导入）。

一句话：**它把图变成 Agent 的一次上下文调用，让 Agent 不需要再 grep/read。**

### 2.3 一张表对比

| 维度 | Graphify | CodeGraph | 对 CodeHive 的含义 |
|---|---|---|---|
| 核心定位 | 仓库知识图谱的**分析与可视化** | Agent 的**代码上下文引擎** | 我们两者都需要，但先做后者 |
| 使用形态 | Python 库 + skill + CLI + MCP | MCP + CLI + 库 | CodeHive 已有内置工具，不需要另起 MCP |
| 解析 | tree-sitter，约 40 语言 | Rust kernel + tree-sitter，30+ 语言 | 保持 Python/Java，不追语言矩阵 |
| 存储 | `graph.json` + networkx，可选图数据库 | SQLite + FTS5 | 继续 PostgreSQL + pgvector |
| 图模型 | 节点/边 + `EXTRACTED/INFERRED/AMBIGUOUS` | 节点/边 + `provenance` + `unresolved_refs` | **补 provenance 与未解析引用** |
| 查询方式 | 图遍历，不用向量 | 图遍历 + FTS/名称匹配，不用向量做主召回 | 向量负责“是什么”，图负责“怎么连/改了会怎样” |
| 输出 | 子图文本、报告、HTML、wiki | 逐行源码 + 调用路径 + 影响面 | **输出原文，而不是摘要** |
| 增量 | SHA256 缓存 + watch + git hook | 文件监听 + daemon + sync | 先做“过期检测”，再做自动同步 |
| 图级洞察 | 社区、god nodes、意外连接、导入环 | 影响面、受影响测试、循环导入 | **社区 + god nodes + 入口点**最值得抄 |
| LLM 使用 | 只用于文档/媒体，代码不用 LLM | 代码完全不用 LLM | 保持索引确定性、可复现 |
| 规模策略 | 5000 节点后切社区聚合视图 | 机器自适应 worker + 输出预算 | 先控制输出预算，再谈规模 |
| 最值得借鉴 | 图级情报、provenance、报告 | 单工具 explore、源码原文、新鲜度、受影响测试 | 见 §5 清单 |

## 3. 它们真正的差异

### 3.1 Graphify 把图当“产物”，CodeGraph 把图当“接口”

Graphify 的用户是**人**：打开 `graph.html`、读 `GRAPH_REPORT.md`、用 `query/path/explain` 回答
“这个模块和那个模块为什么连在一起”。所以它重视**社区、可解释边、报告、wiki**。

CodeGraph 的用户是**Agent**：一次 `explore` 调用要足够回答一个问题，否则 Agent 会退回 Read/Grep。
所以它重视**源码完整性、调用路径、影响面、输出预算、新鲜度**。

CodeHive 同时有“人”和“Agent”两个消费者，但当前两边都没吃满：

- 人这边：Explorer 有文件树、Monaco 和符号侧栏，但没有仓库级代码图视图；
- Agent 这边：`search_code` 只返回 preview，关系只用于召回扩展，影响分析 API 已有但没进工具链。

### 3.2 一个反直觉的结论：不要把“图查询”做成很多工具

CodeGraph 的作者在 `docs/design/agent-codegraph-adoption.md` 里记录了一次 A/B：

- 工具描述改写的“引导”效果很弱；
- 新增工具（如 `trace`、`context`）的选用率反而更低；
- 真正有效的杠杆是**覆盖度**（更多调用关系能静态连起来）和**充分性**（一次返回就够，Agent 不再 Read）。

所以我们的方案不是加 `find_callers`、`find_callees`、`impact`、`trace` 四个工具，
而是加**一个** `explore_code`，把路径/影响面作为它的可选输出。这与 CodeHive 现在工具已经不少
的现状也一致。

## 4. CodeHive 现状与差距

### 4.1 已经有的

| 能力 | 现状 | 位置 |
|---|---|---|
| AST 解析 | Python / Java，符号、import、调用、继承 | `backend/app/kb/languages/` |
| 关系存储 | `relations` 表，三态 `resolved/ambiguous/unresolved` | `backend/app/models/index.py` |
| 混合检索 | 向量 + 关键词 + 符号 + 1-hop 图扩展，RRF | `backend/app/kb/retrieval.py` |
| 快照索引 | 不可变 `index_job_id`，活动快照原子切换 | `backend/app/services/index_service.py` |
| 增量索引 | content_hash + mtime/size 短路 + embedding cache | 同上 |
| 影响分析 | 有界 BFS，入/出/双向，未解析边单列 | `backend/app/services/impact_service.py` |
| 引用校验 | `file:line` 引用与工具结果对齐 | `backend/app/services/chat_service.py` |
| 评测 | A 组检索、C 组影响、F 组 Agent Harness | `benchmarks/` |

### 4.2 五个具体差距

1. **Agent 拿到的是摘要，不是源码。**
   `search_code` 只返回 `preview[:400]` 和行号，Agent 必须再 `read_file`。
   一次“登录逻辑在哪”的问答，通常是 `search_code → read_file × 2~3`，工具调用和上下文都浪费。
2. **关系行号在落库时丢了。**
   `ParsedRelation.line` 有值，但 `index_service.py` 组装 `pending_relations` 时只传了
   `relation.meta`，没有把 `line` 放进去；前端“谁调用我”只能给调用者的定义行，不能给调用点。
   另外 `_persist_relations` 用 `(source, target_name, type)` 去重，多个调用点被折叠成一条。
3. **import 永远不解析。**
   `FileImport.target_file_id` 在代码里只有 `None` 赋值，没有解析逻辑。
   这导致：跨文件调用只能靠“全局唯一名字”碰运气；文件级依赖图、导入环、受影响测试都做不了。
4. **图只用于召回，不用于回答。**
   `retrieval.py` 的图扩展是把邻居的 chunk 加进候选，最终仍然是“片段列表”；
   没有“从 A 到 B 的调用路径”“改 A 会影响谁”这类结构化回答。
5. **没有全局结构，也没有新鲜度。**
   Agent 不知道仓库分成哪些子系统、入口在哪、哪些是核心符号；
   索引之后文件被改，工具仍按旧快照给行号，没有 staleness 提示。

### 4.3 不要丢掉的现有优势

- **快照可复现**：Graphify/CodeGraph 都是“当前工作区”模型，CodeHive 的 `index_job_id` 更适合做实验。
- **引用校验**：我们已经在“回答必须能落到 file:line”上做了硬约束，这是很多同类项目没有的。
- **多智能体 + 沙箱**：图能力可以直接服务 Coder/Tester/Reviewer，而不是只服务问答。
- **评测管线**：A/C/F 三组已经能测“检索、影响、Agent 工具循环”，新增能力可以量化。

## 5. 借鉴清单（按 ROI 与依赖排序）

| 编号 | 里程碑 | 借鉴点 | 来源 | 落地位置 | 预期收益 | 人日 |
|---|---|---|---|---|---|---|
| M1 | 图数据补全 | 边带调用点、provenance、sites | Graphify / CodeGraph | `index_service.py`、`ParsedRelation`、`Relation.meta` | 影响面可指到调用行；为推断边留出可信度 | 2–3 |
| M1 | 图数据补全 | import 解析（两遍） | CodeGraph | `index_service.py` 新增 `_resolve_imports` | 跨文件解析率、文件级依赖图、受影响测试的前提 | 2–3 |
| M2 | Agent 查询面 | 单工具 `explore_code`：源码 + 调用路径 + 影响面 | CodeGraph | `kb/explore.py`、`agents/chat_tools.py` | 工具调用下降、Read 次数下降、回答更完整 | 3–4 |
| M2 | Agent 查询面 | 输出预算与分级渲染 | CodeGraph | `kb/explore.py` | 控制上下文膨胀，避免“图回答比 grep 还贵” | 1–2 |
| M3 | 图级情报 | 社区 + god nodes + 入口点 + 导入环 | Graphify | `kb/insights.py`、`api/index.py`、新页面 | Agent 先有全局方向；前端有图可看 | 3–4 |
| M3 | 图级情报 | 仓库地图注入系统提示 | Graphify | `chat_service.py` | 减少“不知道从哪开始”的探索调用 | 1 |
| M4 | 影响与测试 | 受影响测试（反向依赖闭包） | CodeGraph | `impact_service.py`、`api/tests.py`、`change.py` | 测试从全量变定向；答辩演示点 | 2 |
| M5 | 可选 | 架构报告 / wiki / 建议问题 | Graphify | `kb/report.py`、新端点 | 论文与演示材料 | 2–3 |
| M5 | 可选 | `# WHY:` / `# NOTE:` 理由节点 | Graphify | 解析器、`explore_code` | 回答“为什么这么写” | 1–2 |
| M5 | 可选 | watch / git hook 自动增量 | 两者 | `services/`、脚本 | 索引新鲜度 | 2–3 |

**最小切片（5–7 人日）**：M1 的“边带调用点 + provenance”+ M2 的 `explore_code` 主路径
+ 系统提示同步。做完就能演示“问一句，一次调用返回源码、调用路径和影响面”，
并且能立刻用 F 组指标对比 `read_file` 次数。

## 6. M1：先把图数据补全

### 6.1 边带调用点、sites 与 provenance

**现状**：

```python
# index_service.py
pending_relations.append(
    (source_id, repo_file.id, relation.target_name, relation.type, relation.meta)
)
```

`relation.line` 被丢掉；`_persist_relations` 的 `seen` 按 `(source_id, target_name, type)` 去重，
同一目标的多处调用只剩一条。

**改法**：

1. `ParsedRelation` 增加 `column`（可选）；组装时写入：

```python
meta = {
    **(relation.meta or {}),
    "line": relation.line,
    "col": relation.column,
    "origin": "extracted",      # AST 直接抽取
    "confidence": 1.0,
}
```

2. 去重从“跳过”改为“合并”：

```python
key = (source_id, target_name, relation_type)
entry = seen.get(key)
site = {"line": line, "col": col}
if entry is None:
    meta["sites"] = [site] if line else []
    meta["site_count"] = 1 if line else 0
    seen[key] = meta
else:
    if len(entry.get("sites", [])) < 20:
        entry["sites"].append(site)
    entry["site_count"] = entry.get("site_count", 0) + 1
```

3. 读接口补字段：`ReferenceOut`、`ImpactOut.edges`、`explore_code` 的调用路径都返回
   `line` / `sites` / `origin` / `confidence`。

**provenance 与 resolution_status 不混用**：

| 字段 | 回答的问题 | 取值 |
|---|---|---|
| `resolution_status` | 名字有没有唯一解析到目标 | `resolved / ambiguous / unresolved` |
| `origin` | 这条边是源码里明确的，还是推断的 | `extracted / inferred` |
| `confidence` | 推断边有多可信（0–1） | AST 边恒为 1.0 |

这正是 Graphify 的规则：**静态解析用状态，LLM/推断才用 confidence，两者不能混。**

### 6.2 import 两遍解析

**目标**：把 `FileImport.target_file_id` 填上，并在关系解析时优先走 import 绑定。

1. **建模块索引**：解析时把 `module_name_for(path)` 写进 `RepoFile.meta["module"]`；
   Java 用 package 名。最终得到 `module -> file_id`。
2. **解析 import**（在符号落库后、关系解析前）：
   - Python：`from app.auth.service import AuthService` → `imported_name = "app.auth.service.AuthService"`；
     从最长前缀开始找 `module -> file_id`，找不到前缀就退到父模块。
   - Java：`import com.foo.bar.OrderService` → 按包路径匹配 `package/OrderService.java`；
     通配 import 记为 unresolved，不猜。
   - 命中则写 `target_file_id` 和 `resolution_status=resolved`；多候选写 `ambiguous`。
3. **关系解析优先用 import 绑定**：`_resolve_target` 增加第一优先级：
   `(source_file_id, target_name)` 的 imported name → 目标文件 → 目标文件内的符号；
   再走现有的 qualified / 同文件 / 全局唯一。
4. **增量**：`_reuse_file_snapshot` 目前把 import 复制成 `target_file_id=None`；
   因为 import 解析是每代重跑的后处理，这没问题，只要后处理覆盖全量新快照即可。

**验收**：

- 新增索引统计：`import_resolved / import_ambiguous / import_unresolved`。
- 在 CodeHive 自身与 `examples/sample-java` 上，import 解析率 ≥ 80%；
- C 组影响分析 Precision/Recall 不下降，`unresolved` 数量下降；
- 新增文件级依赖图，为 M3/M4 提供输入。

### 6.3 过期检测（freshness）

CodeGraph 的做法值得直接借：查询返回的文件如果索引后被改过，就在响应顶部提示，
并避免把旧行号当最新源码。

**MVP（建议先做）**：

- 新增 `backend/app/kb/freshness.py`：
  ```python
  async def check_files(root: Path, files: list[RepoFile], budget_ms: int = 50) -> FreshnessReport
  ```
  - 先 `stat` 比较 `size` 与 `mtime_ns`（`RepoFile.meta["mtime_ns"]` 已有）；
  - 只有 mtime 变了才读文件算 hash，且限制总字节数与时间预算；
  - 返回 `stale: list[path]`、`unchecked: list[path]`。
- `search_code` / `explore_code` 的结果如果 `stale` 非空，在工具输出第一行加：
  `⚠ 以下文件在索引后有改动，行号可能偏移：...；如需最新内容请重新索引或直接 read_file。`
- 前端在 Explorer 顶部加同样的 banner，并提供“增量重建”按钮（复用现有 `POST /index`）。

**先不做**：后台 watcher / daemon。它需要额外依赖与生命周期管理，先把“提示”做对。

## 7. M2：`explore_code`——一个工具替代 search + read 循环

### 7.1 为什么是一个工具

CodeGraph 的 A/B 结论是：新增窄工具不如扩展一个强工具，Agent 的选用率更低；
描述改写的引导效果也弱。真正让 Agent 不再 Read 的是**一次返回足够完整**。

所以 `explore_code` 的定位是：

> 结构性问题（“X 在哪 / 怎么工作 / 改了会坏什么 / A 到 B 怎么走”）的**默认入口**；
> 返回带行号的源码，等价于已经 Read 过；`search_code` 保留给纯关键词检索与老调用方。

### 7.2 工具 schema

```json
{
  "type": "function",
  "function": {
    "name": "explore_code",
    "description": "一次返回结构化代码上下文：相关符号的带行号源码、调用路径和影响面。用于回答“X 在哪、怎么工作、改它会坏什么、A 到 B 怎么走”。返回的源码带行号且来自当前工作区，视为已经读过，不要再 read_file 验证。",
    "parameters": {
      "type": "object",
      "properties": {
        "query": {"type": "string", "description": "自然语言问题，或符号/文件名的组合"},
        "symbols": {"type": "array", "items": {"type": "string"}, "description": "可选的精确符号名/限定名"},
        "path": {"type": "string", "description": "可选的文件或目录"},
        "from_symbol": {"type": "string", "description": "可选：调用路径起点"},
        "to_symbol": {"type": "string", "description": "可选：调用路径终点"},
        "depth": {"type": "integer", "minimum": 1, "maximum": 3, "default": 2},
        "include_source": {"type": "boolean", "default": true},
        "token_budget": {"type": "integer", "minimum": 1000, "maximum": 12000, "default": 6000}
      },
      "required": []
    }
  }
}
```

约束：`query / symbols / path / from_symbol+to_symbol` 至少给一个；代码里校验，不依赖 schema。

### 7.3 管道

```text
输入
→ 解析锚点：显式 symbols / 路径 / query 中的标识符与文件名
→ 种子召回：
   1) 精确 qualified_name / name 匹配
   2) symbols 名称 ILIKE
   3) hybrid_search（向量 + 关键词 + 符号）
   4) 路径匹配
→ 图扩展：CALLS / EXTENDS / IMPLEMENTS / IMPORTS，1–2 跳
→ 排序与预算分配
→ 读文件切片（resolve_within 守卫）
→ 渲染：源码 + 调用路径 + 影响面 + 未解析边
→ 生成 citations（每个源码区间一条）
```

实现上复用现有能力：

- 符号查询：`file_service.search_symbols` / 直接的 `Symbol` 查询；
- 召回：`hybrid_search`；
- 影响面：`impact_service.analyse`（限制 depth 和节点数）；
- 路径：对 `relations` 做 BFS（建议新增 `kb/graph.py`，把路径查找与影响遍历抽出来，供
  `explore_code` 和 `impact_service` 共用）。

### 7.4 输出格式

````markdown
## 探索：登录流程在哪里实现
索引快照：3f2a… · 136 文件 · 2 分钟前

### backend/app/api/auth.py:18-30 — login_route (function)
```python
18	@router.post("/login")
19	async def login_route(payload: LoginRequest, ...):
...
```

### backend/app/services/auth_service.py:42-78 — AuthService.login (method)
```python
42	async def login(self, username: str, password: str) -> Token:
...
```

### 调用路径
login_route (backend/app/api/auth.py:18) → AuthService.login (backend/app/services/auth_service.py:42)  [EXTRACTED]
AuthService.login → TokenService.issue (backend/app/services/token_service.py:66)  [EXTRACTED]
TokenService.issue → JwtEncoder.encode (backend/app/security/jwt.py:31)  [INFERRED, 0.85]

### 影响面（反向 2 跳）
- 3 个文件 / 5 个符号依赖 AuthService.login
- 调用点：backend/app/api/auth.py:24, backend/app/api/admin.py:51, ...
- 未解析边：2 条（`ldap_authenticate`，backend/app/services/auth_service.py:61）

### 未找到精确符号时
未找到 `Foo.bar` 的定义。候选：`FooBar.baz`（.../foo.py:12）、`bar`（.../util.py:8）。
请用 `symbols=["FooBar.baz"]` 重试，或提供文件路径。
````

**关键点**：

- 源码行号格式与 `read_file` 一致（`<n>\t<line>`），让 Agent 可以直接引用/编辑；
- 每条调用边带 `origin` 与 `confidence`；未解析边单列，不假装不存在；
- 找不到时给候选，不猜测——Graphify 的“歧义拒绝”做法；
- 影响面只给摘要 + 前几个调用点，不把整张图倒出来。

### 7.5 预算与分级渲染

| 规则 | 取值 | 理由 |
|---|---|---|
| 总预算 | 默认 6000 tokens，最大 12000 | 与现有 `MAX_CONTEXT_TOKENS` 对齐 |
| 显式命名符号 | 完整函数体；单符号上限 200 行 | 用户/Agent 点名的必须完整 |
| 超长符号 | 头部 + 调用了本次其他符号的行窗口 | 不整段截断，保留关键跳转 |
| 1-hop 邻居 | 签名 + docstring 首行 | 控制上下文 |
| 小文件 | ≤120 行且是种子时整文件 | 避免“只给半个文件”导致再 Read |
| 文件数上限 | 8 | 超过就按分数截断 |
| 测试/生成/vendor 文件 | 分数 × 0.3 | 避免 helper/测试抢占预算 |
| 截断提示 | 放**响应顶部**，带“如何缩小查询”的提示 | 底部提示会被忽略 |

### 7.6 系统提示与引用规则必须同步改

当前系统提示写的是：

> “先用 search_code / grep 定位目标符号，再只精读相关片段”
> “写行号引用之前必须用 read_file 读过目标文件”

如果只加工具不改提示，Agent 仍会为了满足引用规则再 `read_file`，`explore_code` 的收益会被抵消。
建议改为：

> - 结构性问题优先 `explore_code`；它返回的带行号源码视为已经读过，不要再 `read_file` 验证。
> - 只有 `explore_code` 明确标注“未返回源码/文件已过期”时，才用 `read_file` 补读。
> - `search_code` 用于纯关键词/路径查找；拿到候选后仍用 `explore_code` 取上下文。

此外，`read_file` 与 `explore_code` 的源码切片都走 `resolve_within`，安全边界不变；
`explore_code` 返回的每个区间都进 citations，现有“未核实引用”校验继续生效。

### 7.7 验收

- 新增 G 组（结构问答）10 题，每题给出 `gold_paths` + `gold_call_edges`：
  - `read_file` 调用次数下降 ≥ 40%；
  - 总工具调用下降 ≥ 20%；
  - 路径命中率（call edge precision/recall）≥ 0.8；
  - 无未核实引用；
  - 单次 `explore_code` p95 延迟 < 1.5s（不含 LLM）。
- F 组现有 12 题作为回归：`path_recall` 不下降，`tool_calls` 不上升。

## 8. M3：图级情报与仓库地图

### 8.1 计算什么

在索引完成、关系落库之后，新增 `backend/app/kb/insights.py`，计算：

| 产物 | 算法 | 用途 |
|---|---|---|
| 文件级依赖图 | `FileImport.target_file_id` + 聚合后的跨文件 CALLS | 社区、导入环、受影响测试 |
| 社区 | networkx Louvain（`seed=0`） | 子系统划分、repo map |
| god nodes | 符号度数 / PageRank Top 20（排除测试/生成） | 告诉 Agent“核心在哪” |
| 入口点 | 路由注解（`@router.get`、`@RequestMapping` 等）+ 无入边函数 | “从哪开始读” |
| 导入环 | 文件图上的简单环，长度 ≤ 6，最多 20 条 | 架构风险提示 |

标签不调用 LLM：用社区内文件的公共路径前缀（如 `backend.app.services`）或最高度数文件所在目录。
这与 Graphify 的 “LLM-free labels” 一致，也避免索引成本不可控。

### 8.2 存哪里

- MVP：写进 `IndexJob.stats["insights"]`，随快照不可变；旧快照自然保留旧情报。
- 读取：`GET /workspaces/{id}/map` 返回：
  ```json
  {
    "index_job_id": "...",
    "communities": [
      {"id": 0, "label": "backend.app.services", "files": 23, "symbols": 180, "examples": ["AuthService", "ChatService"]}
    ],
    "god_nodes": [{"name": "ChatService", "path": "...", "degree": 42}],
    "entry_points": [{"name": "login_route", "path": "...", "kind": "function", "route": "/login"}],
    "cycles": [["a.py", "b.py", "a.py"]]
  }
  ```
- 如果 `stats` 太大（>100KB），再拆独立表；MVP 不拆。

### 8.3 怎么给 Agent 用

两种方式，建议都做但分先后：

1. **系统提示注入（先做）**：`chat_service` 在索引存在时，拼一段 ≤400 tokens 的 repo map：
   ```text
   ## 仓库地图（来自当前索引）
   主要子系统：
   - backend.app.services（23 文件）：AuthService, ChatService, IndexService
   - backend.app.agents（18 文件）：Orchestrator, Supervisor, Blackboard
   入口点：login_route (/login), chat_stream (/chat/stream)
   核心符号：ChatService（42 条关系）、IndexJob（31 条）
   ```
   只在文件数 >30 时注入，避免小仓库浪费 token。
2. **`explore_code` 的 `query` 为空/过泛时返回地图**：作为兜底，不新增工具。

### 8.4 前端 Code Map

复用已有 `@xyflow/react`（`AgentFlow.tsx` 已经用了）：

- 新页面 `/workspaces/:id/map`，ActivityBar 加入口；
- 节点 = 社区（可折叠）+ 社区内 Top 3 符号；边 = 跨社区依赖；
- 点击符号 → 跳 Explorer 对应文件行；
- 顶部显示 god nodes / 入口点 / 导入环列表；
- 只读，不做编辑。

这是最直观的“代码变成知识图谱”的演示界面，成本主要是布局与数据映射，不需要新依赖。

### 8.5 验收

- 1k 文件仓库，情报计算 < 2s，索引总时长增加 < 10%；
- `GET /map` p95 < 300ms；
- repo map 注入后，F 组 `tool_calls` 不上升、首轮定位准确率提升；
- 社区数量与人工观察的模块划分大致一致（抽样 3 个仓库）。

## 9. M4：受影响测试（`affected`）

CodeGraph 的 `codegraph affected` 是“改动文件 → 受影响的测试文件”，很适合接到 CodeHive 的
Coder → Tester 回路里。

### 9.1 算法

```text
输入：changed_paths（来自 git diff 或 patch）
→ 映射到当前快照的 RepoFile
→ 反向 BFS：FileImport.target_file_id（谁 import 了我）
              + 跨文件 CALLS 聚合（谁调用了我文件里的符号）
→ 距离 ≤ 3
→ 过滤测试文件（语言插件的 is_test_file：test_*.py / *_test.py / *Test.java / src/test/）
→ 返回 [{path, distance, reason_path}]
```

### 9.2 接入点

- `POST /workspaces/{id}/affected-tests {paths, depth}`；
- `change.py` 在 Coder 产出 patch 后：
  1. 计算 changed files；
  2. 查 affected tests；
  3. Tester 先跑这些测试；全绿则跳过全量；有失败再跑全量确认；
  4. `AgentStep` 记录“定向测试 3 个 / 全量 27 个”。
- Run Detail 页面显示“影响测试”，点击跳到测试文件。

### 9.3 验收

- 在 `examples/sample-python` / `sample-java` 与 CodeHive 自身：
  - 测试选择召回率（被选中的测试 / 真正受影响的测试）≥ 90%；
  - 定向测试耗时比全量下降 ≥ 50%；
  - 无测试可选中时明确回退全量，不假装“没有影响”。

## 10. M5：可选项

| 项 | 借鉴 | 做法 | 何时做 |
|---|---|---|---|
| 架构报告 | Graphify `GRAPH_REPORT.md` | 从 `insights` 生成 Markdown：子系统、god nodes、导入环、建议问题；`GET /workspaces/{id}/report` | 论文/演示需要时 |
| 理由节点 | Graphify rationale | 解析 `# WHY:` / `# NOTE:` / `// WHY:`，写进 `Symbol.meta["rationale"]`，`explore_code` 输出时附上 | 有明确“为什么”问题时 |
| watch / git hook | 两者 | 先做 `POST /index` 的增量触发 + Explorer banner；再加 git post-commit hook | 索引频繁过期时 |
| 会话内去重 | CodeGraph dedup | 同一 chat run 记录已发送的文件区间，重复时回指 | 只有实测发现重复浪费才做 |

## 11. 不抄什么

| 不抄 | 原因 |
|---|---|
| 换 Neo4j / 图数据库 | 当前规模 1–2 跳用 PostgreSQL + 内存 networkx 足够；换存储是重写，收益低 |
| 换 SQLite + FTS5 | CodeHive 已经用 Postgres + pgvector，事务与快照更合适 |
| Rust 解析内核 / 30+ 语言 | Python/Java 是明确范围；语言矩阵会拖垮单人维护 |
| PDF / 图片 / 音视频多模态 | 与“代码知识库 + 多智能体”主线无关 |
| 用 LLM 抽取代码语义 | 破坏索引确定性、可复现与成本边界；Graphify 自己也不对代码这么做 |
| 强制 Hook 拦截 Read/Grep | CodeGraph 的 A/B 显示会显著增加工具调用与耗时，Agent 会绕路 |
| 把整张图渲染进上下文 | 必须做预算与截断；否则图回答比 grep 还贵 |
| 独立的 MCP server | CodeHive 已有内置工具循环；多一个进程只增加启动与调试成本 |

## 12. 排期与依赖

```text
M1 图数据补全（2–3 人日）
  ├─ 边带调用点 / sites / provenance
  └─ import 两遍解析
        ↓
M2 explore_code（3–4 人日）
  ├─ 锚点解析 + 图扩展 + 源码切片
  ├─ 预算 / 分级渲染 / 引用
  └─ 系统提示同步
        ↓
M3 图级情报（3–4 人日）
  ├─ 文件图 + 社区 + god nodes + 入口点
  ├─ GET /map + 系统提示注入
  └─ Code Map 页面
        ↓
M4 受影响测试（2 人日）
  └─ 反向依赖闭包 + change 回路
        ↓
M5 可选（2–6 人日）
```

**如果只有一周**：M1 的边数据 + M2 的 `explore_code` + 系统提示，先拿到“工具调用/Read 下降”的
可量化结果；M3/M4 放到下一轮。

**依赖关系**：M3 的社区和 M4 的受影响测试都依赖 M1 的 import 解析；所以不要先做前端图，
否则只能画出一张缺边的图。

## 13. 风险与回退

| 风险 | 表现 | 缓解 |
|---|---|---|
| 输出过大 | `explore_code` 一次塞满上下文 | 严格 token 预算、文件/符号上限、顶部截断提示、签名降级 |
| 推断边误连 | 路径看起来通但实际不是 | `origin=inferred` + `confidence`；`unresolved` 单列；不静默猜 |
| 社区不稳定 | 两次索引社区编号变化 | 固定 `seed=0`；情报只在快照内使用；不跨快照比较 |
| networkx 内存 | 大仓库 OOM | 先做文件级图；节点上限；必要时只算文件图 |
| import 解析歧义 | 跨包同名 | 记录 `ambiguous`，不填 `target_file_id`；影响面里显示“未解析” |
| 评测噪声 | 单次结果不可信 | 复用现有 `--repeat`；固定索引快照；新增 G 组用确定性检查 |
| 破坏现有检索 | 默认模式被改动 | `explore_code` 复用 `hybrid_search`，不改默认 `mode=vector`；A 组作为回归门禁 |

## 14. 评测与论文口径

### 14.1 复用现有三组

| 组 | 现状 | 新增用途 |
|---|---|---|
| A 检索 | Recall@5/10、MRR、Top-1 | 回归门禁：新能力不能让默认检索变差 |
| C 影响 | Precision / Recall / F1、unresolved | 边数据与 import 解析的直接收益 |
| F Agent Harness | 路径命中、工具调用、引用校验 | `explore_code` 的核心证据：Read 次数与总调用下降 |

### 14.2 新增 G 组（结构问答）

建议 10 题，覆盖：

- “X 的调用链从入口到实现经过哪些函数？”
- “修改 X 会影响哪些文件/符号？”
- “这个仓库有哪几个子系统，入口在哪？”
- “A 和 B 之间有没有调用路径？”

每题记录：

```json
{
  "id": "g-flow-001",
  "prompt": "登录请求从路由到 token 签发经过哪些函数？",
  "gold_paths": ["backend/app/api/auth.py", "backend/app/services/auth_service.py"],
  "gold_call_edges": [["login_route", "AuthService.login"], ["AuthService.login", "TokenService.issue"]],
  "max_tool_calls": 3
}
```

指标：路径 precision/recall、工具调用数、`read_file` 次数、延迟、未核实引用。

### 14.3 消融

| 臂 | 配置 | 想证明 |
|---|---|---|
| baseline | `search_code + read_file` | 当前形态 |
| explore | `explore_code` | 单工具是否减少调用与 Read |
| explore + map | 增加 repo map 注入 | 全局结构是否减少首轮探索 |
| explore + map + affected | 增加受影响测试 | 测试选择是否减少耗时 |

外部项目的 benchmark 数字（Graphify 的 token 压缩、CodeGraph 的 88% fewer tool calls）
只作为“同类工作自报数据”引用，不作为 CodeHive 的实验结论。

## 15. 答辩/论文可讲的点

1. **为什么不是纯向量检索？**
   向量擅长“语义相似”，但不回答“谁调用谁 / 改它会影响谁”。CodeHive 用向量做召回、
   用符号图做结构与影响，两者职责分离。
2. **为什么不用 Neo4j？**
   当前 1–2 跳查询用 PostgreSQL 递归 CTE + 内存 networkx 足够；引入图数据库会增加部署与一致性成本。
3. **为什么推断边要标 provenance？**
   静态解析无法覆盖反射、动态分发、Spring 代理；标 `extracted/inferred` 并保留 `unresolved`，
   比“看起来都能解析”更诚实，也让评测能区分错误来源。
4. **借鉴与自研的边界？**
   借鉴的是“单工具上下文”“边 provenance”“社区/repo map”“受影响测试”这些机制；
   自研的是快照索引、引用校验、多智能体审批与沙箱闭环。前者是手段，后者是项目主线。
5. **怎么证明有效？**
   用 A/C/F 三组做回归，用新增 G 组测结构问答；指标不是“感觉更好”，而是 Read 次数、
   工具调用数、路径 P/R、受影响测试召回率。

## 16. 最小实施清单（可直接开工）

- [x] `ParsedRelation` 增加 `column`；`index_service` 写入 `line/col/origin/confidence/sites`（2026-11-02）。
- [~] `ReferenceOut` / `ImpactOut` 返回调用点行号与 provenance；前端 SymbolPane 展示待补（2026-11-02）。
- [x] 新增 `_resolve_imports`，填 `FileImport.target_file_id`；`_resolve_target` 优先用 import 绑定（2026-11-02）。
- [x] 新增 `kb/graph.py`：`neighbours()`、`shortest_path()`、`load_symbols()`（2026-11-02）。
- [x] 新增 `kb/explore.py`：锚点、种子、扩展、预算、切片、渲染、新鲜度提示（2026-11-02）。
- [x] `chat_tools.py` 注册 `explore_code`，`chat_service.py` / `subagents.py` 更新系统提示（2026-11-02）。
- [x] 新增 `tests/test_explore_render.py`、`test_explore_integration.py`、`test_import_resolution.py`、`test_freshness.py`（2026-11-02）。
- [x] 新增 `kb/insights.py`：文件图、子系统、god nodes、入口点、导入环；写入 `IndexJob.stats["insights"]`（2026-11-02）。
- [x] 新增 `GET /workspaces/{id}/map`，并在聊天系统提示里注入 ≤1200 字符的 repo map（2026-11-02）。
- [x] 新增前端 Code Map 页面（`/w/:id/map`）：子系统卡片、核心符号、入口点、导入环（2026-11-02）。
- [x] 新增 `affected_service`、`POST /workspaces/{id}/affected-tests`；change 流水线按受影响测试收窄沙箱 target，Run Detail 展示影响测试（2026-11-02）。
- [x] 新增 `tests/test_insights.py`，并在索引集成测试里覆盖 `/map` 情报与受影响测试（2026-11-02）。
- [ ] 跑 F 组与新增 G 组，记录基线对比。
