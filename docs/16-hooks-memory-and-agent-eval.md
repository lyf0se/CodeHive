# 16 · Hooks、记忆整理与 Agent 运行评测

> 版本：v0.1 · 2026-10-31
> 目标：把 Agent Harness 从“能用”推进到“可干预、可维护、可复现验证”

## 1. Hooks

### 1.1 配置

项目级 `<workspace>/.codehive/hooks.json`，用户级 `~/.codehive/hooks.json`；
两者都加载，项目级先执行。

```json
{
  "hooks": {
    "pre_tool": [
      {"matcher": "read_file,search_code", "command": "python .codehive/hooks/guard.py",
       "timeout": 10, "enabled": true}
    ],
    "post_tool": [
      {"matcher": "*", "command": "python .codehive/hooks/audit.py", "enabled": true}
    ]
  }
}
```

| 字段 | 说明 |
|---|---|
| `matcher` | 工具名，逗号分隔，支持 `*` 通配（如 `mcp_*`） |
| `command` | shell 命令，工作目录是工作区根 |
| `timeout` | 默认 10s，最大 60s |
| `enabled` | 必须显式 `true`；`hooks_enabled`（默认 true）是全局总开关 |

### 1.2 协议

- stdin 收到一行 JSON：`{event, tool, arguments, workspace}`；`post_tool` 还有 `output`。
- `pre_tool` 退出码 2，或 stdout 返回 `{"decision": "block", "reason": "..."}`，
  本次工具调用被阻止，模型收到 `{"ok": false, "error": "blocked by hook: ..."}`。
- 退出码 0 时 stdout 的文本或 JSON 里的 `note` / `context` 会作为附注写回
  工具结果（最多 3 条、每条 500 字符），模型可以看到。
- 命令输出截断 2,000 字符；环境变量过滤 `KEY/TOKEN/SECRET/PASSWORD/CREDENTIAL`。
- 命中危险模式（`rm -rf`、`git push`、`curl | sh` 等）的命令直接跳过并记录附注，
  避免 hook 阻塞工具循环。
- 任何 hook 失败/超时都不会中断对话，只影响这一条附注。

### 1.3 实现

| 能力 | 文件 |
|---|---|
| 配置加载、匹配、执行、结果解析 | `backend/app/agents/hooks.py` |
| 接入工具循环 | `backend/app/services/chat_service.py`（`_run_tool_loop` / `_attach_hook_notes`） |
| 总开关 | `backend/app/core/config.py`（`hooks_enabled`） |

配置按 mtime 缓存，工具循环里不会反复读盘。`GET /workspaces/{id}/memory` 同时
返回当前生效的 hook 列表，方便排查。

## 2. 自动记忆整理

### 2.1 触发

- 每次回答结束（流式与非流式）检查一次项目记忆 `.codehive/memory.md`；
- 条目数 ≥ 15 或总长度 ≥ 4,000 × 70% 时，后台异步整理，不阻塞回答；
- `/memory` 命令强制整理，并把结果直接作为回答返回（不经过 LLM 生成）。

### 2.2 整理方式

有 LLM 时让它合并重复/同义条目、丢掉一次性过程信息，输出 ≤ 20 条；
LLM 失败或未配置时退化为确定性去重 + 截断（保留最新的条目）。
整理结果写回 `memory.md`，条目前缀统一为当天日期。

接口：

- `GET /api/workspaces/{id}/memory` → 项目/全局条目、注入文本、生效 hooks
- `POST /api/workspaces/{id}/memory/consolidate?force=true` → before/after、是否用了 LLM

> 后续设计：把当前的扁平 `memory.md` 升级为“core + archival + episodic”三层，
> 引入自动提取、结构化 observation 与渐进式检索，见
> [21 · 分层记忆设计](21-memory-design.md)。Phase 1–3 已于 2026-11-02 实现；
> 本文 §2 描述的是 v1 的整理逻辑，v2 的检索注入与评测见 21 §9。

## 3. Agent 运行的可复现评测（F 组）

### 3.1 数据集

`benchmarks/datasets/agent_harness.json`（v0.2）：针对 CodeHive 仓库自身的 12 个可核实问题，
覆盖工具循环、技能、MCP、索引、Test Lab、前端渲染、上下文压缩、hooks、记忆、引用校验、
git diff 与设置界面；每题声明 `expect_paths`、`expect_tools`、`max_tool_calls`、`max_seconds`。

### 3.2 运行

```bash
python benchmarks/agent_harness_eval.py --label 2026-10-31-F-harness --reindex
python benchmarks/agent_harness_eval.py --label 2026-10-31-F-harness-r3 --repeat 3
```

- `--reindex` 先强制重建索引，避免代码改动后引用校验对不上；
- `--repeat N` 每题重复 N 次，用于衡量稳定性；
- `--task` 只跑指定题，`--workspace` 指定其它工作区。

### 3.3 产物

```text
benchmarks/results/<label>/
  config.json     模型、索引快照、git commit、数据集版本、prompt 版本
  results.csv     每题每次一行
  summary.json    pass_rate / path_recall / stability / trace_hashes ...
  traces/<task>-r<n>.json   step 序列、引用、回答、耗时、trace_hash
```

### 3.4 评分

`pass` 需要同时满足：

1. 没有传输错误；
2. 预期文件全部出现在回答或引用里（路径精确匹配，大小写不敏感）；
3. `unverified_refs` 为空（引用必须是相对工作区根的完整路径，且行号与索引一致）；
4. 回答里没有 `<invoke>` / `<tool_call>` / `</s>` 之类的工具调用标记；
5. 工具调用次数不超过预算。

工具命中率单独统计（`tool_match_rate`）：检索上下文已经足够时，直接回答也是
合理行为，不因此判失败。`trace_hash` 对工具序列、引用集合与回答正文取 SHA-256，
同一题多次运行可以直接对比；“可复现”在这里指**评测过程与配置可复现**，
模型输出本身不保证逐字一致，因此用 `stability` 衡量结论一致性。

### 3.5 顺带修的两个质量问题

- 部分网关在“带 tool 历史、`tool_choice=none`”时会把工具调用写成正文；
  现在强制收尾时追加“只输出自然语言”的系统提示，并对最终正文做兜底清理
  （`backend/app/agents/text_utils.py`）。
- 模型经常调用一个不存在的 `grep` 工具；现在补了真正的 `grep` 内置工具
  （工作区正则搜索，遵守忽略目录与二进制/大小限制），子代理也能用。

### 3.6 首轮结果（`2026-10-31-F-harness`，6 题 × 2 次）

| 指标 | 值 |
|---|---|
| pass_rate | 0.8333（10/12） |
| path_recall | 1.0000 |
| tool_match_rate | 1.0000 |
| avg_tool_calls | 7.0 |
| avg_latency_ms | 30,262 |
| unverified_refs | 6 |
| malformed_answers | 0 |
| stability | 0.6667 |

两处失败都是模型只写文件名（`registry.py` / `config.py`）导致引用歧义，回答内容正确但
无法唯一核实。首轮（`2026-10-31-F-harness-before-fix`）只有 0.1667，主要原因是引用校验
只接受精确路径、前端文件不在索引里；这两点在评测过程中一并修掉：

- 索引外文件（前端、文档）按工作区实际行数核对；
- 只接受相对工作区根的完整路径，不再做后缀/文件名补全（见下）。

### 3.7 收紧引用规则后（`2026-10-31-F-harness-strict`）

系统提示、收尾提示、子代理提示与内置技能统一要求“完整相对路径，不能只写文件名”；
校验器同步收紧：`registry.py`、`app/mcp/registry.py` 这类路径直接记为未核实。
结果：pass_rate 0.9167（11/12）、unverified 3、stability 0.8333；
唯一失败仍是同一题的另一轮退化成短路径。详见 `docs/09-evaluation.md` §21.5。

### 3.8 保存前自动补全（`2026-10-31-F-harness-autofix`）

保存回答前做一次确定性补全：短路径如果在索引 + 工作区里有唯一后缀匹配，就替换成
完整相对路径；有多个匹配或没有匹配则保持原样、继续记未核实。`done` 事件带最终
`content`，前端用它替换流式显示的版本；非流式与多智能体运行同样处理。

结果：pass_rate 1.0000（12/12）、unverified 0、stability 1.0000，12 次回答里 2 次发生
补全。实现见 `backend/app/kb/citations.py` 的 `normalize_citations` / `rewrite_citations`。

## 4. 边界

- hook 命令用系统 shell 执行，不是沙箱；危险模式只做关键词拦截。
- 记忆整理只处理项目记忆，全局 `~/.codehive/memory.md` 需要手工维护。
- F 组评测依赖运行中的后端与已索引的工作区；模型和索引变化会改变分数，
  对比时先看 `config.json` 是否一致。

### 3.9 数据集 v0.2（`2026-10-31-F-harness-v2`）

扩到 12 题、每题 3 次：pass_rate 0.9722（35/36）、path_recall 1.0、unverified 0、
stability 0.9167。唯一失败是 `h-loop-001` 的第三次运行 18 次工具调用超预算（回答本身正确）；
4 次运行直接基于检索上下文作答、没有调用工具。详见 `docs/09-evaluation.md` §21.7。

### 3.10 预算与收敛提示（`2026-10-31-F-harness-v3`）

`h-loop-001` 预算提到 20，系统提示加入“先定位再精读、三步内收敛”。结果 pass 35/36、
平均工具调用 6.67 → 5.83、耗时 30.1s → 29.0s；`h-loop` 三次全过，但 `h-cite-001`
有一次 0 工具调用并写出不存在的引用。详见 `docs/09-evaluation.md` §21.8。

### 3.11 引用核对规则（v4 → v5）

v4 在提示词里要求“引用行号前必须读过文件”，但示例里写了 `backend/app/x.py:12-20`，模型复述示例后被校验器扫到，
加上一次“先检索再回答”的过程性回答，成绩反而降到 34/36。v5 去掉具体示例路径、补充“信息不足直接说明缺什么”，
12 题 × 3 次全部通过（pass 1.0、unverified 0、stability 1.0、平均 5.67 次工具调用）。
详见 `docs/09-evaluation.md` §21.9。
