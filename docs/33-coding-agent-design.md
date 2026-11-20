# 33 · CodeHive Coding Agent 架构设计

> 版本：v0.2 · 2026-11-20
> 上游：[00 · 文档索引](00-index.md) / [15 · Agent Harness](15-agent-harness.md) / [21 · 分层记忆设计](21-memory-design.md) / [25 · Harness v2 总体设计](25-codehive-harness-v2.md) / [32 · Harness v2 终审报告](32-harness-v2-completion-audit.md)
> 状态：**Phase 1–4 核心能力已落地**（本文档严格区分「设计目标」与「实际代码落地状态及已知运行边界」，分阶段核查台账见 `§10.1`）

---

## 1. 背景与现状诊断

CodeHive 早期围绕“代码知识库问答与多智能体实验”建设了扎实的工程底座，已包含 AST 符号图谱、混合检索、分层记忆 v2、执行隔离网关、快照回滚与 Harness v2 治理原语。但现有主聊天链路仍保留明显的**代码问答（Q&A / RAG）基因**，距离主力级 Coding Agent（对标 Claude Code 的交互体验，叠加 CodeHive 独有的代码图谱与可信恢复能力）存在结构性断层。

### 1.1 当前已实现的工程基石（Verified Baseline）

| 能力域 | 已有模块与能力 |
|---|---|
| 主对话与工具循环 | `backend/app/services/chat/{prepare,stream,tools,persist,answer,session_runner}.py`；支持流式推理输出、并发工具与子代理调度、运行中插话（`interjections`）、`ask_user` 互动提问、分层权限模式（`ask / auto / full`） |
| 脱机执行与断线补帧 | `backend/app/services/chat/session_runner.py`（已接入 `/chat/stream`）：生成生命周期与 HTTP 连接解绑，支持单调递增 `seq` 缓冲与 `Last-Event-ID` 断线续订 |
| 代码知识图谱与影响面 | `backend/app/kb/explore.py`、`backend/app/kb/graph.py`、`backend/app/services/{affected_service,impact_service}.py`：`explore_code` 一次返回符号带行号原文、上下游调用签名与未解析边；`freshness.py` 检查磁盘文件是否过期 |
| 代码编辑安全原语 | `backend/app/agents/chat_tools.py`（`record_file_read` / `check_file_read` 读前校验）、`backend/app/harness/sandbox.py`（`PatchOverlay` Diff 预览 + `ApplyGate` 写入门禁）、`backend/app/services/checkpoint_service.py`（写前文件级快照与回滚） |
| 轻量静态诊断 | `backend/app/agents/diagnostics.py`（`check_file_diagnostics`）：写后自动执行 Python `ast.parse` 与 JSON 解析校验并回流 |
| 统一进程执行底座 | `backend/app/harness/execution.py`（`ExecutionService`）：收口参数归一化（`shell=False`）、危险命令/路径越界拦截与 Docker/Subprocess 沙箱路由 |
| 分层记忆 v2 | `backend/app/agents/{memory,memory_store,memory_extract,memory_reflect}.py`：Core Memory（`.codehive/memory.md`）常驻 + Postgres/pgvector 归档检索 + 自动脱敏提取 + 确定性反思去重 |
| 模型协议适配 | `backend/app/ai/protocols.py`、`backend/app/ai/model_directory.py`：原生支持 `openai`（Chat Completions）、`responses`（OpenAI Responses）、`anthropic`（Anthropic Messages）三种线协议及按角色覆盖配置 |
| Harness v2 治理原语 | `backend/app/harness/{ledger_store,approval_store,projections,sse_compat}.py`、`frontend/src/lib/sessionClient.ts`：已具备 append-only 账本、原子审批消费（exactly-once）与浏览器状态机原语 |

### 1.2 从“代码问答”转向“Coding Agent”的 5 个遗留断层

| 维度 | 现状表现 | Coding 场景下的瓶颈 |
|---|---|---|
| **角色定位与目标闭环** | `backend/app/services/chat/prepare.py` 的 `SYSTEM_PROMPT` 定位为“代码问答助手”，要求“三步内能回答就不要继续调用工具” | 缺少“调研 → 修改 → 诊断/测试验证 → 失败自愈 → 确认交付”的工程闭环驱动 |
| **轮次与输出预算** | `backend/app/core/config.py` 默认 `agent_max_tool_rounds = 8`、`llm_max_tokens = 2048`；`types.py` 默认 `HISTORY_MESSAGES = 6`、`HISTORY_TOTAL_CHARS = 4000` | 真实编码任务常需 15–50 轮工具交互与大段代码输出，现有阈值在跨文件修改中极易截断或半路强制收尾 |
| **每轮自动 RAG 与前缀抖动** | `prepare_chat()` 每轮对用户输入默认执行 `hybrid_search` 并拼接上下文，且将动态检索到的 `memory_index` 插进 `systems` 列表 | Coding 连续提问（如“修这个报错”）时强制检索引入无关噪音；动态修改系统前缀导致多轮工具调用时 LLM Prompt Cache 失效 |
| **机械两轮工具输出折叠** | `tools.py` 的 `_mask_stale_tool_observations` 将早于最近 2 轮且 >1200 字的 tool 输出折叠为占位符 | 第 1 轮读过的文件在第 4 轮准备编辑时已被折叠，导致模型丢失上下文并频繁重读或编辑失败 |
| **改后图谱与验证闭环断裂** | `index_service.py` 采用整代快照重建；`diagnostics.py` 仅有 AST/JSON 语法校验；`affected_service.py` 尚未接入 Agent 工具链 | 连续改码时 `explore_code` 易受旧索引影响；无法在编辑后自动触发单文件 lint/typecheck 与精准受影响测试 |

---

## 2. 总体架构与核心设计范式

### 2.1 产品定位与主控范式

- **核心交互形态**：以 **Claude Code 式交互式结对编程**为主体验——用户与 Agent 在同一本地工作区实时协作，高频查看 Diff 预览、按需放行命令、随时中断或插话纠偏。
- **主干编排范式**：采用 **“强单 Agent 长循环 + 按需只读 Subagent”** 作为默认架构（而非多阶段固定流水线）：
  - 主循环（`tools.py`）持有完整问题上下文，自主规划、读写代码、跑命令并依据真实反馈自愈修复；
  - 大范围调研（理清模块架构、全库引用排查、方案边界复核）通过 `run_subagent` 派发给隔离上下文的只读子代理（`explorer` / `locator` / `verifier`），支持并发执行并将结论压缩回传；
  - 复用 Harness v2 的 `ExecutionService`、`PatchOverlay`/`ApplyGate`、`ApprovalStore` 与 `LedgerStore` 作为可信底层设施。

### 2.2 沙箱安全边界：“大脑在沙箱外，手脚按风险进沙箱”

智能体**不是**整体运行在沙箱内部，否则沙箱必须持有 LLM API Key、访问记忆库并连通外网，一旦被项目代码或 Prompt Injection 攻破即发生凭证与宿主机泄露。边界设计如下：

```text
┌─────────────────────────── 可信区（宿主机 / CodeHive 后端）───────────────────────────┐
│  Agent 主循环（大脑） · 上下文工程 · 分层记忆库 · 代码知识图谱 · LLM 凭证 · 审批网关   │
└───────────────────────────────────────┬─────────────────────────────────────────────┘
                                        │ 仅下发结构化工具参数（Tool Call）
          ┌─────────────────────────────┼─────────────────────────────┐
          ▼                             ▼                             ▼
┌───────────────────┐     ┌──────────────────────────┐     ┌──────────────────────────┐
│  L1 只读感知层     │     │  L2 工作区读写层          │     │  L3 进程执行层（手脚）    │
│  ReadOnlyView     │     │  Edit / Write + Overlay  │     │  ExecutionService        │
│  Code Graph 查询  │     │  Checkpoint 快照守护     │     │  本地受限子进程 / Docker  │
└───────────────────┘     └──────────────────────────┘     └──────────────────────────┘
```

### 2.3 取消默认前置 RAG，转向“Agentic Search + Code Graph 雷达”

- **关闭 Coding 模式下每轮自动前置 `hybrid_search`**：用户显式 `@文件` 或打开聚焦文件仍直接进入上下文，其余代码探索全权交由 Agent 按需调用工具，保证上下文高信噪比与 Prompt Cache 稳定。
- **分层感知体系**：
  1. **L0 全局骨架**：大项目（`> 30` 文件）在静态前缀提供精简 `Repo Map`；
  2. **L1 图谱雷达（CodeHive 核心优势）**：结构性探索优先调用 `explore_code`，一次拿回目标符号原文、上下游调用签名与未解析边标记；
  3. **L2 精准读写**：编辑前用 `read_file` / `grep` / `glob` 核对磁盘原文并刷新读时间锁。

---

## 3. 动手能力、编辑协议与执行边界

### 3.1 代码编辑协议收敛（Phase 1）

为兼容任意厂商与强弱不同的模型，**放弃要求模型手写易错行号的 Diff 作为主力方式**，统一收敛为：

- **主力 `edit_file`（Search & Replace）**：支持局部精确替换，并内置 **4 级容错匹配**：
  1. **精确唯一匹配**（首选）；
  2. **忽略行尾空白匹配**；
  3. **缩进与空白归一化匹配**（容忍空格/空行微差，按原缩进风格回写）；
  4. **诊断式报错**：未匹配或命中多处时，返回具体命中行号列表或磁盘当前最接近片段（带行号），引导模型下一轮一次修对。
- **辅助 `write_file`**：定位于新建文件或小型文件整体覆写。
- **保留读前锁（Read-Before-Edit）**：延续并强化 `record_file_read` / `check_file_read`，禁止盲写未读过或自上次读取后已被外部修改的文件。

### 3.2 工作区策略与 `ExecutionRoot` 抽象（Phase 1 / Phase 4）

- **当前主力策略（直接修改真实工作区 + Checkpoint 守护）**：Agent 直接修改当前注册的工作区文件，配合实时 Diff 预览与写前快照回滚，便于用户直接在 IDE 观察和联动调试。
- **演进抽象（`ExecutionRoot`，Phase 3 抽象 / Phase 4 落地 Worktree）**：将所有读写、诊断、测试、Checkpoint 工具的路径根收口至统一的会话级 `ExecutionRoot` 对象。当前指向主工作区路径；后续阶段仅需将某会话的 `ExecutionRoot` 指向独立 **Git Worktree** 目录，即可无痛解锁多会话并行改造与后台无人值守分支开发。

### 3.3 命令与测试执行分级（Phase 1 / Phase 4）

基于“本地环境复用优先 + 风险分级 + 未信任隔离”原则，扩展现有 `ExecutionService`：

| 风险级别 | 典型操作 | 默认执行环境 | 审批策略 |
|---|---|---|---|
| **L1 · 只读探测** | `git status/diff/log`、`ruff check`、`tsc --noEmit`、`pytest --collect-only` | 已信任工作区：本地受限子进程（锁定 `cwd`、过滤密钥 env） | **免审批**，允许 Agent 高频自主探查 |
| **L2 · 常规构建与测试** | `pytest`、`uv run`、`pnpm test/build`、`mvn test` | **已信任工作区**：本地受限子进程（复用本机 `.venv` / `node_modules` / `.m2`）<br>**未信任仓库 / 手动开启隔离**：`DockerSandbox`（Phase 4 强制接入） | 按会话 `approval_mode` 与同类放行规则处理 |
| **L3 · 高危与外溢红线** | `rm -rf`、`git push`、`git reset --hard`、访问工作区外路径、`curl \| sh`、`sudo` | 受控拦截 | **永远强制单次人工审批**（`auto` 模式也不放行） |

**进程执行必需护栏（Phase 1）**：
1. **防卡死环境注入**：默认注入 `CI=true`、`GIT_TERMINAL_PROMPT=0`、`PIP_NO_INPUT=1`、`NPM_CONFIG_YES=true`，防止交互式命令提示挂死整轮任务；
2. **整棵进程树清理**：Windows 与 POSIX 下超时或中止时强制终止子进程树，防止后台测试残留进程锁死文件；
3. **输出智能截断与落盘**：单次命令回传模型仅保留首部概要 + 尾部关键报错/失败用例摘要，完整输出写入会话临时日志文件路径供按需 `read_file`；
4. **可配置终端 Shell 执行工具（`pwsh`）**：除 argv 直跑的 `run_command` / `run_tests` 外，提供 `pwsh` 工具支持按用户在「设置 → 通用 → 终端 Shell」中所选的默认 Shell（默认 `powershell`，支持切换 `powershell`、`pwsh`、`bash`、`git_bash`、`cmd` 等，或由单次参数 `shell` 覆盖）包装为受控非交互命令交由 `ExecutionService` 执行，并共享同一套三级命令风险分级与会话同类审批机制。

---

## 4. 模型与订阅无关接入层（Phase 1）

目标是不绑定特定厂商 SDK 或固定计费方式，支持任意兼容主流协议的模型、本地推理服务与订阅代理。

### 4.1 协议层与凭证层解耦（`CredentialProvider`）

在现有 `backend/app/ai/protocols.py`（`openai` / `responses` / `anthropic`）基础上，将鉴权抽象为独立策略：
- **静态 API Key**：官方直连或兼容网关（DeepSeek / OpenAI / Anthropic / OpenRouter 等）；
- **OAuth / 动态 Token 刷新**：面向支持 OAuth 授权的官方订阅通道，支持过期前自动续期与请求头动态注入；
- **本地与统一代理端点**：支持 Ollama / vLLM / LM Studio / LiteLLM 等自定义 `base_url` 零阻拦接入。

### 4.2 模型能力画像（`ModelCapabilities`）

升级 `backend/app/ai/model_directory.py`，消除全链路写死参数（如 `llm_max_tokens = 2048`）：
- `context_window`：真实模型上下文窗口大小，直接驱动下文第 7 节自适应水位线；
- `max_output_tokens`：编码默认放宽至 `8192–16384`（受模型上限约束），避免大块代码或结构化工具参数被截断；
- `supports_prompt_cache`：针对 Anthropic 自动注入 `cache_control` 断点，针对 OpenAI / DeepSeek 依靠稳定前缀自然命中；
- `is_reasoning_model`：自动处理推理模型温度参数豁免与多轮工具调用中的 `reasoning_content` 回传/剥离规则；
- `supports_parallel_tool_calls`：不支持单轮多工具并行的模型自动退化为顺序工具执行。

### 4.3 按角色成本路由

保留并强化 `llm_role_models` 角色映射：
- `coder / chat`（主循环）：绑定用户指定最强推理/编码模型；
- `subagent`（只读探索）、`compaction`（历史交接压缩）、`memory_extract`（后台观察提取）：支持绑定轻量高性价比模型，降低延迟与订阅额度消耗。

---

## 5. 双速实时代码知识图谱（Phase 2）

当前 `backend/app/services/index_service.py` 采用“整代快照切换（新建 `IndexJob` → 全库复用/嵌入 → 切换 `active_index_job_id`）”，若每次 `edit_file` 都触发全库 Job 会引发锁冲突与秒级阻塞。为此采用**“热层同步 Overlay + 冷层防抖异步”**双速机制：

```text
Agent 改写文件 (edit_file / write_file)
  │
  ├──▶ [热层 · 同步毫秒级 (~20ms)] 内存 Dirty Graph Overlay
  │       • 仅对改动文件单文件重跑语言插件 AST 解析
  │       • 刷新内存中的 File -> Symbols（最新起止行号）与本文件出边（imports / calls）
  │       • explore_code 查询时：Postgres 基础图 + 内存热层覆盖，源码片段直接读磁盘
  │       ⇒ 保证下一毫秒调用 explore_code / impact 分析 100% 实时一致
  │
  └──▶ [冷层 · 异步防抖 (3–5s 或轮次收尾)] Debounced Incremental Worker
          • 合并高频连续改动的脏文件集合，仅局部更新数据库 Symbol / Relation 与反向依赖边
          • 异步重算变动 Chunk 的向量 Embedding（不阻塞编码主循环）
          • 预留 File Watcher（监听用户在 IDE 的手动修改），与热层共享同一增量入口
```

全量 `IndexJob` 快照重建仅保留用于**新工作区冷启动、`git pull` / 切分支、或跨目录大规模重构**。

---

## 6. 验证与自愈闭环（Verification Loop，Phase 2）

将行为链路从 `读 → 改 → 汇报` 重塑为工程闭环：`定位 → 计划 → 修改 → L1 即时诊断 → L2 定向验证 → 自愈/熔断 → 交付`。

1. **L1 · 编辑后毫秒级单文件诊断（升级 `backend/app/agents/diagnostics.py`）**
   - 在现有 Python `ast.parse` 与 `json.loads` 基础上，自动探测工作区环境可用 CLI 工具（如 `ruff check` / `pyright` / `tsc --noEmit` / `eslint`）；
   - 文件落盘后仅针对**本次修改文件**跑一次轻量检查（超时 2–3s），将 Error 级别诊断直接附在 `edit_file` / `write_file` 返回结果中，**零额外轮次当场提示模型自修**；
   - 长期演进：Phase 4 可选接入常驻 LSP（Language Server Protocol）实现跨文件实时类型感知。
2. **L2 · 图谱驱动的精准测试与报错降噪**
   - 将 `backend/app/services/affected_service.py` 与 `impact_service.py` 暴露为 Agent 工具（并在连续编辑收尾时自动提示受影响测试路径），引导 Agent 优先运行关联测试子集，最后按需全量回归；
   - 对失败测试输出做结构化降噪：提取失败用例名、断言对比（Expected vs Actual）及属于工作区源码的堆栈帧，过滤框架噪音。
3. **防死循环熔断（Doom Loop Detector）**
   - 记录连续修改与验证周期的错误指纹（文件 + 错误类型/签名）；
   - 若连续 2–3 轮修改后相同报错反复出现、或失败测试数不降反升，向循环注入强熔断指令：禁止继续盲目试错，强制模型在「重读完整上下文换方案」「调用 Checkpoint 回退」「调用 `ask_user` 汇报已尝试思路与卡点」三者中择一。
4. **交付前验证软门禁（Completion Gate）**
   - 采用**软门禁默认**：在系统提示与收尾检查中要求“修改代码后交付前必须给出基于本次修改之后的诊断/测试验证结果”；若仓库无现成测试环境或仅为草稿演示，允许明确说明未验证原因后交付。

---

## 7. 长程上下文工程与编码记忆协同（Phase 1 / Phase 2）

### 7.1 静态前缀稳定 + 动态尾部追加（最大化 Prompt Cache）

```text
┌────────────────── 静态稳定前缀（整场会话不变，命中 Prompt Cache）──────────────────┐
│ 1. Coding Agent SYSTEM_PROMPT（工程闭环规范、工具优先级、软门禁约束）             │
│ 2. 固定 Tool Schemas（不随轮次中途增删）                                           │
│ 3. Repo Map（大项目骨架） + 三级 AGENT.md（instructions.py）                        │
│ 4. Core Memory（.codehive/memory.md 常驻核心约定）                                │
├────────────────── 动态演进区（仅向尾部追加，禁止回插修改前缀）──────────────────────┤
│ 5. 历史工程工作现场摘要（Compaction 产物，固化于 history 首部）                      │
│ 6. 对话历史 + 本轮 Tool Call/Result 轨迹（受自适应水位线管理）                       │
│ 7. 本轮 User 消息 + 显式 @文件 + 按需附带的相关记忆线索                              │
└───────────────────────────────────────────────────────────────────────────────────┘
```

- 动态检索到的归档记忆不再插入 `systems` 中间，改为附在当前轮动态区块，确保 `systems` 前缀哈希稳定。

### 7.2 自适应水位线三级瘦身与长程运行

取消硬编码 `agent_max_tool_rounds = 8` 与 `HISTORY_TOTAL_CHARS = 4000`，默认工具轮次放宽至 **30–50 轮**，默认**全自动跑到任务完成**（依赖用户随时终止、流式插话与 Doom Loop 熔断兜底）。上下文按绑定模型的 `context_window` 占比分级治理：

1. **Level 1 · 语义微裁剪（约 55% 水位，零 LLM 成本）**
   - 替代当前机械按 2 轮折叠的 `_mask_stale_tool_observations`：
   - **优先保留（保护区）**：当前正编辑或近期读过的活跃文件最新原文、最近一次未解决的报错堆栈、最新 `todo_write` 状态；
   - **优先压缩**：同一文件更早期的重复 `read_file`（折叠为“已被第 N 轮更新读取”）、已成功通过的冗余日志、大范围 `list_dir` / `grep` 过期结果。
2. **Level 2 · 工程工作现场 Compaction（约 75%–80% 水位，升级 `compaction.py`）**
   - 保留现有四段式结构并升级为**可续跑工作交接单**，强制记录：
     1. 核心目标与业务/技术约束；
     2. Todo 进度（已完成 / 当前步骤 / 剩余）；
     3. **Working Set**：本轮已修改文件清单、对应 Checkpoint ID、核心符号坐标；
     4. **排障台账**：当前未决错误及**已尝试过但失败的方案**（防止压缩后失忆重复踩坑）。
3. **Level 3 · Subagent 上下文卸载（主动预防）**
   - 大范围跨目录阅读与假设校验强制建议通过 `run_subagent` 卸载到独立短上下文执行（子代理共享完整只读工具集：`explore_code`、`search_code`、`read_file`、`list_dir`、`grep`、`glob`、`lsp_definition`、`lsp_references`、`find_affected_tests`），主上下文仅吸纳高密度结论。

### 7.3 Memory v2 的编码化调优（Phase 2）

基于现有分层记忆（[21 · 分层记忆设计](21-memory-design.md)）：
- **高 ROI 编码记忆导向**：在 `memory_extract.py` 提示词中重点强化提取「项目构建/测试/迁移命令」「项目特有不可违背的硬约束」「架构取舍理由」，抑制一次性报错流水；
- **文件路径即时触发（Just-in-Time Recall）**：利用 `memory_store.py` 已有的 `files` 匹配能力，当 Agent `read_file` 或准备编辑特定核心文件时，若命中关联的 `constraint / bugfix` 记忆，随工具返回附带 1–2 条紧凑提醒；
- **代码变更保鲜**：当记忆绑定的关键文件发生大幅改动时，自动加注“关联文件已变更，参考前需核对现行代码”。

---

## 8. 人机协同、安全边界与可恢复性（Phase 3）

1. **Plan → Execute 同会话一键流转**
   - 保留 `/plan`（只读研究模式），计划输出后在 UI 提供**「批准并开始执行」**操作：确认后在**当前会话内**直接解除 `PLAN_MODE_BLOCKED` 工具锁，并将计划条目写入 `todo_write`，复用已调研的完整上下文无缝开写。
2. **审批体验升级（4 动作 + 红线拦截）**
   - 基于现有 `interactions` 与 `PatchOverlay` Diff 预览，为审批卡片提供：
     - **允许这一次（Allow Once）**；
     - **本会话同类放行（Allow for Session）**：例如放行本会话后续 `pytest` 命令或特定目录写操作；
     - **拒绝并附纠偏理由（Reject with Feedback）**：把用户的文字原因作为 tool error 原文回传模型，让模型当场调向；
     - **红线硬拦截**：`rm -rf`、`git push`、`git reset --hard`、越界路径等永远要求单次确认。
3. **双粒度时光机回滚（升级 `checkpoint_service.py`）**
   - 保留单步工具级快照；新增**轮次级（Turn-level）检查点**，在每条用户新消息触发执行前标记逻辑基线，支持一键撤回整轮多文件改动，恢复至本轮对话前现场。
4. **接通持久化 Ledger 与长任务断线续传**
   - 将现有 `SessionRunner` 内存事件缓冲与 Harness v2 已验原语（`ledger_events`、`approval_requests` 原子消费、`sse_compat` gap 补帧与前端 `sessionClient.ts`）打通，实现浏览器刷新不丢步骤、待审批任务跨刷新可恢复。

---

## 9. 评测闭环（Execution-Based Eval，Phase 3）

在现有 `benchmarks/`（检索评测与 LLM Rubric）基础上，补齐面向编码真实效果的**执行态评测体系**：

- **Execution Pass@1**：选取 10–20 个带隐藏验收测试的真实编码任务（覆盖单文件修 Bug、跨文件改签名、补单测、小型功能开发），严格按 **Fail-to-Pass（需求通过）+ Pass-to-Pass（无回归）** 判定；
- **过程健康度指标**：`edit_file` 首次命中率、L1/L2 失败后自愈率、死循环触发率、单任务平均轮次与 Cache 命中估算；
- **两大核心对比实验**：
  1. **Code Graph 消融**：同一大项目跨文件修改集，对比 `纯 grep/read` vs `explore_code + 热层增量图` 的工具轮次与 Token 消耗；
  2. **跨模型/订阅矩阵**：同一评测集跑通不同协议与梯度的模型，验证协议、编辑容错与预算自适应的通用性。

---

## 10. 分阶段实施路线（Phase 1 – Phase 4）

| 阶段 | 核心交付物 | 退出验收标准 |
|---|---|---|
| **Phase 1：主循环重塑与通用模型层** | 1. 重写 `SYSTEM_PROMPT` 为工程交付闭环；Coding 模式关闭默认每轮 `hybrid_search`<br>2. `ModelCapabilities` + `CredentialProvider` 解耦，放宽轮次（30–50）与输出上限<br>3. `edit_file` 4 级容错与诊断报错<br>4. 静态稳定前缀 + 水位线语义微裁剪 + 工程工作现场 Compaction<br>5. `ExecutionService` 三级命令权限 + 防卡死 env + 进程树清理 + 输出截断 | 长程单会话能稳定连续完成跨多文件修改（15+ 轮不截断、不丢失活跃源码）；`edit_file` 容错与防卡死单测全过；支持多协议模型切换 |
| **Phase 2：验证闭环与实时 Code Graph** | 1. 热层内存 AST Overlay + 冷层防抖后台增量索引<br>2. `diagnostics.py` 自动探测本机 CLI Linter/Typechecker<br>3. `affected_service` 接入测试推荐 + 测试输出降噪 + Doom Loop 熔断 + 软门禁<br>4. Memory v2 按路径即时提醒与编码记忆导向 | 修改 Python/TS 文件后毫秒级 `explore_code` 返回最新符号与行号；故意引入语法/类型/测试错误后 Agent 能基于反馈自主修复或触发熔断 |
| **Phase 3：协同体验、断线可恢复与评测** | 1. `/plan` 同会话一键批准转执行<br>2. 会话级同类放行 + 带纠偏理由的审批拒绝<br>3. Turn 级 Checkpoint 整轮回滚 + `ExecutionRoot` 抽象<br>4. 打通 Harness v2 Ledger / `ApprovalStore` 持久恢复<br>5. 建立 Execution Pass@1 评测集并跑通跨模型与图谱消融 | 审批卡片支持同类放行与反馈拒绝；页面刷新后运行轨迹与待审批状态完整恢复；Execution Pass@1 基准脚本可复现运行 |
| **Phase 4：进阶扩展（后续演进）** | 1. 基于 `ExecutionRoot` 落地 **Git Worktree** 隔离并行任务<br>2. 未信任仓库与高危场景强制 `DockerSandbox` 全链路接入<br>3. 按需接入常驻 **LSP** 跨文件语义诊断 | 多会话可在独立 Worktree 并行编码并审查合入；未信任仓库命令执行 100% 强制进入 Docker 隔离 |

### 10.1 分阶段落地状态台账（Phase 1 – Phase 4）

> 下表严格遵循 [00 · 文档索引 §7](00-index.md) 真实原则，仅记录经代码库与测试文件核实落地的模块、端点与明确运行边界。

| 阶段 | 状态 | 核心落地模块路径 | 相关 API 端点 | 对应验证测试文件 | 已知运行边界与环境约束 |
|---|---|---|---|---|---|
| **Phase 1**<br>主循环重塑与通用模型层 | ✅ 已落地 | `backend/app/ai/{capabilities,credentials,protocols,model_directory,runtime}.py`<br>`backend/app/{models/ai_settings,schemas/ai,services/ai_settings_service,api/ai_settings}.py`<br>`backend/alembic/versions/a1f4c8e2d903_add_llm_auth_type_and_role_models.py`<br>`backend/app/agents/{file_editing,context_budget,compaction,chat_tools}.py`<br>`backend/app/services/chat/{prepare,tools,types}.py`<br>`backend/app/harness/execution.py`<br>`frontend/src/features/settings/AiSettingsPanel.tsx` | `POST /api/workspaces/{workspace_id}/chat/stream`<br>`GET /api/ai/config`<br>`PUT /api/ai/config` | `backend/tests/test_phase1_coding_agent.py`<br>`backend/tests/test_file_editing.py`<br>`backend/tests/test_model_capabilities.py`<br>`backend/tests/test_protocols.py`<br>`backend/tests/test_harness_execution.py`<br>`backend/tests/test_phase4_gap_closures.py`<br>`frontend/src/features/settings/AiSettingsPanel.test.tsx` | 1. 依赖 `database_ready` / `workspace` fixture 的部分集成用例在本地无 Postgres 实例时自动 `skip`（CI 设 `CODEHIVE_REQUIRE_DB=1` 强制校验）；<br>2. 无外部真实模型 API Key 时，多协议及长程工具循环行为基于离线 mock gateway 回归验证；<br>3. AI 模型配置已实现全栈落盘与 UI 配置（`frontend/src/features/settings/AiSettingsPanel.tsx`），支持 `llm_auth_type`（`api_key` / `oauth` / `none`）与 `llm_role_models` 按角色模型路由（Alembic 迁移 `a1f4c8e2d903`）。 |
| **Phase 2**<br>验证闭环与实时 Code Graph | ✅ 已落地 | `backend/app/kb/{hot_graph,explore,freshness}.py`<br>`backend/app/services/{affected_service,index_service}.py`<br>`backend/app/agents/{diagnostics,verification,memory_store,memory_extract}.py`<br>`backend/app/services/chat/{prepare,tools,stream}.py` | 沿用 `POST /api/workspaces/{workspace_id}/chat/stream`（工具内嵌 `explore_code`、`find_affected_tests` 与 L1/L2 验证回流） | `backend/tests/test_hot_graph.py`<br>`backend/tests/test_phase2_verification.py`<br>`backend/tests/test_phase2_coding_memory.py`<br>`backend/tests/test_phase2_integration.py` | 1. 热层 AST Overlay（`hot_graph.py`）与冷层防抖调度器为进程内内存状态；<br>2. L1 CLI 诊断（`ruff`、`pyright`、`eslint` 等）按宿主机可执行工具自动探测，缺失时静默降级为 Python `ast.parse` / JSON 语法检查；<br>3. 数据库索引与记忆持久检索集成用例在无 Postgres 时自动 `skip`。 |
| **Phase 3**<br>协同体验、断线恢复与评测 | ✅ 已落地 | `backend/app/agents/{approval_session,plan_transition,interactions}.py`<br>`backend/app/services/{checkpoint_service,execution_root}.py`<br>`backend/app/services/chat/session_runner.py`<br>`benchmarks/coding_eval.py`<br>`benchmarks/datasets/coding_tasks.json`<br>`frontend/src/features/chat/{InteractionCards,MessageRow}.tsx`<br>`frontend/src/features/chat/useChatSession.ts` | `GET /api/workspaces/{workspace_id}/conversations/{conversation_id}/status`<br>`GET /api/workspaces/{workspace_id}/conversations/{conversation_id}/stream`<br>`POST /api/workspaces/{workspace_id}/conversations/{conversation_id}/approve-plan`<br>`POST /api/workspaces/{workspace_id}/chat/interactions/{interaction_id}`<br>`GET /api/workspaces/{workspace_id}/conversations/{conversation_id}/checkpoints`<br>`POST /api/workspaces/{workspace_id}/conversations/{conversation_id}/checkpoints/{checkpoint_id}/restore` | `backend/tests/test_phase3_approval_plan.py`<br>`backend/tests/test_phase3_checkpoint_root.py`<br>`backend/tests/test_phase3_backend_integration.py`<br>`backend/tests/test_coding_eval.py`<br>`frontend/src/features/chat/Phase3Collaboration.test.tsx` | 1. `SessionApprovalRegistry` 会话同类放行规则与 `session_runner` SSE 缓冲均为单进程内存态（进程重启后会话级放行规则失效，审批持久化依赖 `ApprovalStore` / `LedgerStore`）；<br>2. Turn 检查点快照落盘于工作区 `.codehive/checkpoints/`；<br>3. `benchmarks/coding_eval.py` 离线参考与代理验证可在无真实模型 Key 下通过注入 mock gateway 运行，真实模型矩阵受外部模型可用性约束。 |
| **Phase 4**<br>Worktree 隔离、Docker 强隔离与常驻 LSP | ✅ 已落地 | `backend/app/services/{worktree_session,execution_root,git_service}.py`<br>`backend/app/harness/{execution,sandbox,test_runner}.py`<br>`backend/app/agents/{lsp_client,diagnostics,chat_tools}.py`<br>`backend/app/services/chat/{prepare,tools,types}.py`<br>`backend/app/schemas/chat.py`<br>`backend/app/api/chat.py`<br>`backend/app/main.py`<br>`frontend/src/lib/api.ts`<br>`frontend/src/store/isolationMode.ts`<br>`frontend/src/features/chat/{WorktreeBar,AiPanel}.tsx`<br>`frontend/src/features/chat/useChatSession.ts`<br>`frontend/src/features/chat/seats/ComposerSeat.tsx`<br>`frontend/src/i18n/messages.ts` | `GET /api/workspaces/{workspace_id}/conversations/{conversation_id}/worktree`<br>`POST /api/workspaces/{workspace_id}/conversations/{conversation_id}/worktree`<br>`POST /api/workspaces/{workspace_id}/conversations/{conversation_id}/worktree/merge`<br>`DELETE /api/workspaces/{workspace_id}/conversations/{conversation_id}/worktree`<br>`GET /api/sandbox/status` | `backend/tests/test_phase4_worktree_session.py`<br>`backend/tests/test_phase4_docker_isolation.py`<br>`backend/tests/test_phase4_lsp.py`<br>`backend/tests/test_phase4_integration.py`<br>`backend/tests/test_phase4_gap_closures.py`<br>`frontend/src/features/chat/Phase4Worktree.test.tsx`<br>`frontend/src/features/chat/seats/ComposerSeat.test.tsx` | 1. **Worktree 隔离**：仅面向有效 Git 仓库（非 Git 目录返回 400）；会话绑定由线程安全内存注册表（`execution_root.py` / `worktree_session.py`）维护，进程重启后不自动持久化恢复绑定；合入前执行主工作区脏检查并在冲突时 fail-closed 自动 `merge --abort` 保留 Worktree（409）；<br>2. **Docker 强隔离**：未信任工作区（缺失信任标记）或 `require_isolation=True`（前端对话栏已通过 `frontend/src/store/isolationMode.ts` + `seats/ComposerSeat.tsx` 提供强隔离开关并全链路透传）时强制进入 `DockerSandbox`，Docker 守护进程不可用时 **fail-closed 报错**、绝不降级至宿主机；<br>3. **常驻 LSP**：按语言自动探测工作区或 PATH 中的 Language Server，缺失或崩溃熔断后安全降级至单文件 CLI/AST 诊断；`chat_tools.py` 已暴露只读符号导航工具 `lsp_definition` 与 `lsp_references`。 |

---

## 11. 死代码清理与架构瘦身台账

随着 CodeHive 从早期实验性多智能体（`orchestrator / supervisor / blackboard` 等已下线路径）收敛到本设计文档确立的架构，为防止历史死代码和僵尸模块持续膨胀上下文与维护负担，确立**“架构变更即清理、不留僵尸路由与孤儿脚本”**原则。

### 11.1 本轮已核实并清理的死代码（2026-11-20）

经全仓 AST 引用图与文本检索核实，以下文件已无任何生产入口引用，已在本轮清理：

| 类别 | 已删除文件 / 清理项 | 原用途与清理依据 |
|---|---|---|
| 后端孤儿模块 | `backend/app/agents/ledger.py` | 已被 `backend/app/harness/ledger.py` 与 `ledger_store.py` 取代，全仓零引用 |
| 后端孤儿模块 | `backend/app/api/deps.py` | 仅含未被引用的 `workspace_dep`，零引用 |
| 后端离线实验残余 | `backend/app/agents/direct_context.py` + `backend/tests/test_direct_context.py` | 早期 AB-2 基线脚本，主链路与 `benchmarks/` 均已零引用 |
| 后端已废弃功能 | `backend/app/services/pr_service.py` + `backend/tests/test_pr.py` | 旧 `AgentRun` PR 草稿生成服务，后端路由已删除且无生产入口 |
| 前端零引用死组件 | `frontend/src/components/layout/LocaleToggle.tsx`、`ThemeToggle.tsx`、`frontend/src/components/ui/Tabs.tsx` | 无任何页面、路由或测试引用 |
| 临时调试脚本 | `frontend/find_unused.cjs`、`inspect_all.cjs`、`inspect_workbench.cjs`、`scratch_modals.cjs` | 未纳入版本追踪的一次性排查脚本 |
| 静态检查冗余 | `chat_tools.py`、`hooks.py`、`harness/execution.py`、`skills/commands.py` 共 13 处 `F401/F841` | 未使用的导入（`asyncio`、`sanitized_environment` 等）及未使用变量 `changed` |

### 11.1.1 第二批架构收敛与死代码清理（2026-11-20）

| 类别 | 已删除文件 / 清理项 | 收敛方案与核实依据 |
|---|---|---|
| 旧沙箱测试执行包 | `backend/app/sandbox/`（`__init__.py`、`base.py`、`runner.py`、`subprocess_runner.py`、`docker_runner.py`） | 已整合迁入 `backend/app/harness/test_runner.py` 并复用 `backend/app/harness/sandbox.py`（`sanitized_environment` 等）后整包移除；`test_service.py`、`test_generation_service.py`、`mcp/client.py` 已完成导入切换 |
| 旧 Episode 记忆模块 | `backend/app/agents/memory_episode.py` + `backend/tests/test_memory_episode.py` | 已正式退役移除；`backend/app/agents/memory_extract.py`（`recover_pending_jobs`）对遗留 `extract_run` 任务执行平滑跳过并标记 `done` 关闭 |
| 前端旧 Runs 多智能体 UI 与失效客户端 | `frontend/src/features/runs/{RunsPage,PrPanel,SpecGraph,SpecGraph.test}.tsx`、`frontend/src/components/agents/AgentFlow.tsx` 及 `frontend/src/lib/api.ts` 中 12 个 `/agent-runs` / `/pr-draft` 方法 | 已整体清理移除；`RunDetailPage.tsx` 已收敛为纯 Harness v2 Trajectory 投影视图，`ActivityBar`、`SidePanel`、`CommandPalette`、`AttentionInbox` 已移除 `/agent-runs` 轮询与旧 Runs 入口 |

### 11.2 待后续专项确认退役的历史残余（当前保留，切勿误删）

以下模块虽已脱离主聊天工作流或处于过渡期，但仍被既有数据库表、兼容层或基准评测引用，需在后续对应阶段明确迁移/下线策略后再一并清理：

| 历史残余项 | 现状与依赖面 | 后续处置建议 |
|---|---|---|
| `AgentRun` 数据模型 | `backend/app/models/agent.py` 仍被 `backend/app/api/metrics.py`、`backend/app/services/usage_service.py`、`backend/app/services/recovery.py`、`backend/app/harness/{run_recorder,impact_graph}.py`、`backend/app/services/chat/persist.py`、`backend/app/services/workspace_service.py` 引用 | 保留作为历史运行记录与度量/投影兼容数据表，待旧 `agent_runs` 数据表完成迁移或归档后再行清理 |
| `backend/app/services/chat_service.py` 兼容门面 | 仍被 `api/chat.py`、`chat_tools.py` 及大量测试直接导入 | 保持门面作为兼容边界；待测试逐步指向 `app.services.chat.*` 后视情况精简 |
| Harness v2 仅评测/投影资产 | `backend/app/harness/{assembly,graph_compiler,run_engine,presets,node_providers,real_handlers,run_recorder,run_store,impact_graph,benchmark_arms,benchmark_v2}.py` | 目前主要服务 `benchmarks/retrieval_v2.py`、Trajectory 投影与 `tests/test_harness_v2_*` 单测；明确保留为**内核/评测资产** |
