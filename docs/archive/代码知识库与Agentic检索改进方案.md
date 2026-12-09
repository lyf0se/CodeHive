# CodeHive 代码知识库与 Agentic 检索改进方案

> 参考基准：《Claude Code 代码检索图解：为什么用 grep 而不用 RAG？》（`xiaolinnote.com/claudecode/source/cc_grep.html`）  
> 目标：保留 CodeHive 在 **AST 符号图谱、影响面分析与 Repo Map** 上的工程优势，同时按实际工程优先级消除传统 RAG 路线带来的冷启动阻塞、索引滞后、切分失真、精确匹配弱与 `grep` 底座短板。

---

## 一、现状对照诊断（文章 6 大痛点 vs CodeHive）

| 维度 | 文章指出的 RAG 痛点 | CodeHive 改造前现状 | 结论 |
|---|---|---|---|
| 1. 冷启动门槛 | 全库建索引与向量化耗时久，无法开箱即用 | `prepare_chat` 校验 `active_index_job_id is None` 直接抛 `index_missing`；前端聊天框与快捷推荐卡同步禁用；且索引仅覆盖 Python/Java | **明确存在** |
| 2. 实时性与索引滞后 | 代码高频修改导致向量库过期 | 虽有 `HotGraphOverlay` 内存热层，但：(1) `DebouncedIndexScheduler` 未挂载 `on_flush` 回调，防抖刷新空转；(2) 全量重建索引后未清理旧热层；(3) `search_code` 查旧冷层且 `IndexedFile` 实例化有运行时 `TypeError` + 全量误报 `stale` 的 Bug | **部分缓解但存在断层与 Bug** |
| 3. 切分难题 | 固定长度切块会截断函数、丢失跨文件依赖 | 已用 tree-sitter AST 切分与调用图谱缓解；但超长符号（>800 tokens）仍按字符硬切，且子块全部复用原符号完整 `start_line`/`end_line` | **局部残留** |
| 4. 精确匹配弱 | 向量近似匹配把相似标识符糊成一团 | `search_code` 工具描述宣称融合检索，实际默认传给 `hybrid_search` 的是 `mode="vector"`（纯向量），且默认 Embedder 为词袋特征哈希 | **在 `search_code` 明显存在** |
| 5. 黑盒与 Token 浪费 | 一次性塞入 Top-K 大块，不可解释且废 Token | 默认关闭前置自动 RAG（`chat_auto_rag_enabled=False`），`explore_code` 返回带行号原文 | **基本规避** |
| 6. Agent 自主决策权 | 模型无法多轮迭代精搜 | 已采用 35 轮 Agentic Loop；但 `grep` 走纯 Python 同步遍历、不认 `.gitignore`、缺 `files_with_matches`/`count`/上下文行且提示词把知识库工具排在最前 | **`grep` 底座与引导待补强** |

---

## 二、按实际优先级排序的改造方案（P0 → P4）

### P0：修复知识库现成 Bug 与名实不符（立即止血，零风险高收益）

1. **修复 `search_code` 新鲜度校验崩溃与模式错配**（`backend/app/agent/extensions/builtin/kb_tools_ext.py`）：
   - 修正原来直接实例化 `typing.Protocol`（`IndexedFile(...)`）导致运行时 `TypeError`、以及传入 `size_bytes=0` + chunk 级 hash 导致把未改动文件误判为 `stale` 的问题；改为按命中路径查询真实 `RepoFile` 记录，并过滤掉与磁盘一致的 `HotGraphOverlay` 热层文件后，再调用 `kb_check_files`。
   - 将 `_exec_search_code` 默认模式与工具描述对齐为 `mode="hybrid"`（向量 + 关键词 + 符号 + 图融合），并在工具 Schema 中暴露 `mode` 参数（`hybrid` / `vector` / `keyword`）。
2. **修复超长符号切块的字符硬切与行号失准**（`backend/app/kb/chunking.py`）：
   - 新增 `_split_lines_with_span`，当符号超出 `max_tokens` 时改为**按完整行边界**切分并保留 5 行重叠上下文（仅超长单行兜底按字符切），为每个 `_part` 子块写入精准递进的 `start_line` / `end_line`。
3. **修复冷层索引完成后的热层残留**（`backend/app/services/index_service.py`）：
   - 在 `_index_workspace` 提交新活动快照后调用 `get_hot_graph().clear_workspace(root)`，避免旧内存热层继续遮蔽最新冷层结果。

---

### P1：前后端联动解除无索引对话阻塞（解决冷启动痛点）

1. **后端允许无索引进入对话**（`backend/app/services/chat/types.py`、`backend/app/services/chat/prepare.py`）：
   - 将 `PreparedChat.index_job_id` 类型调整为 `uuid.UUID | None`。
   - 移除 `prepare_chat` 中 `active_index_job_id is None` 时抛出 `ConflictError("index_missing")` 的硬门禁；无索引时自动跳过 `hybrid_search` 与 `repo_map`，正常装配系统提示、历史、记忆与 `@文件` 引用，让 Agent 直接依赖实时磁盘工具工作。
2. **前端解锁输入与推荐入口**（`frontend/src/features/chat/seats/ComposerSeat.tsx`、`frontend/src/features/chat/MessageList.tsx`）：
   - 移除输入框、发送按钮和首页推荐问题卡片上的 `!hasIndex` 禁用限制；保留轻量的“已索引 / 未索引”状态徽章作为信息提示，不阻塞用户开箱即用。

---

### P2：升级 Agentic Search 底座（补齐 `.gitignore`、`ripgrep` 双引擎与非阻塞执行）

1. **轻量 `.gitignore` 规则匹配器**（`backend/app/kb/gitignore.py`）：
   - 解析工作区 `.gitignore` 与 `.git/info/exclude`，支持注释、目录规则（`/` 结尾）、根锚定（`/` 开头）、`**`、`*`、`?` 以及 `!` 否定规则。
   - **安全底线**：`is_sensitive_relative_path`（`.env*`、`.git`、`.codehive/trusted`）与 `should_ignore_path` 永远优先拦截，`.gitignore` 的否定规则绝不可放行敏感文件。
2. **`list_dir` / `glob` / `grep` 异步化与双引擎搜索**（`backend/app/agent/extensions/builtin/kb_tools_ext.py`）：
   - `list_dir` 与 `glob` 统一放入 `asyncio.to_thread` 执行并接入 `GitIgnoreMatcher`，避免同步扫盘卡死 FastAPI 事件循环。
   - `grep` 升级为**双引擎**：
     - **引擎 A（`ripgrep`）**：系统存在 `rg` 时通过 `asyncio.create_subprocess_exec`（15s 超时、1MB 文件上限）调用 `rg`，自动识别 `.gitignore`，并在后处理再次做路径越权校验与密钥脱敏；
     - **引擎 B（Python 线程池回退）**：无 `rg` 环境或 `rg` 异常时自动回退至 `os.walk` 原地剪枝扫描 + `GitIgnoreMatcher`。
   - 补齐 `grep` 结构化参数：`output_mode`（`content` / `files_with_matches` / `count`）、`case_sensitive`、`context_lines`（0–5 行上下文），使模型可以先用 `files_with_matches` 低成本筛出文件再精细阅读。

---

### P3：打通冷层防抖增量刷新闭环

1. **挂载冷层调度回调**（`backend/app/kb/hot_graph.py`、`backend/app/services/index_service.py`、`backend/app/main.py`）：
   - `DebouncedIndexScheduler` 新增线程安全的 `set_on_flush` 方法。
   - `index_service.trigger_incremental_refresh` 在防抖到期或回合结束 `flush_now` 时校验：(1) 工作区已有活动索引（尊重用户不自动建冷索引的意愿）；(2) 写入发生在主工作区而非 worktree 隔离分支；(3) 无并发索引任务冲突，随后在后台调度 `run_index_job`。
   - 在 FastAPI `lifespan` 启动时挂载回调、关闭时卸载。

---

### P4：工具分工提示词引导与定位重构

- 优化 `backend/app/services/chat/prepare.py` 的 `SYSTEM_PROMPT`，把知识库从“前置必选底座”重新定位为“按场景分工的增强层”：
  - **精确标识符、配置项、报错文案及非 Python/Java 文件** → 优先 `grep`（大范围先 `files_with_matches`）+ `glob` + `list_dir` + `read_file`；
  - **Python/Java 跨文件调用链与影响面** → `explore_code` + `lsp_definition` / `lsp_references`；
  - **模糊自然语言概念（且已建索引）** → `search_code`（默认 `hybrid`）。

---

## 三、兼容性与安全边界说明

1. **API 与字段向后兼容**：`grep`、`search_code` 新增参数均有兼容旧调用方的默认值；`PreparedChat.index_job_id` 保持字段位置不变；前端保留 `hasIndex` 属性用于状态展示与符号面板提示。
2. **文件 API / 影响测试端点边界保留**：`/api/files` 符号查询与 `/api/tests` 影响分析等强依赖索引的端点仍保留索引前置校验，未影响已有契约。
3. **安全不退让**：无论是 `ripgrep` 子进程还是 Python 回退引擎，均严格执行工作区根路径边界校验（`resolve_within`）、敏感文件隔离（`.env*`、`.git`）和密钥输出脱敏（`redact_secrets`）。
