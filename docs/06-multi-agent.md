# 06 多智能体协作设计

> 版本：v0.1 · 2026-10-28
> 上游：05 · 下游：07 / 09

## 1. 设计原则

1. **角色是责任边界，不是人格扮演**：每个角色有独立提示词、工具白名单、输出 schema。
2. **共享黑板，不靠聊天记录传话**：任务状态、上下文、patch、测试结果、评审意见写在同一个结构化对象里。
3. **消息是 JSON，不是自然语言**：`type / from / to / payload / refs`。
4. **评审-返工是核心回路**：Reviewer 驳回 → Coder 带意见重做，最多 N 轮。
5. **人机协同**：计划、diff 两个审批点；未审批不落盘。
6. **全链路可追踪**：每个步骤、工具调用、token、耗时都进 trace。
7. **单 Agent 是基线**：同一任务集上对比，证明多 Agent 的增益。

## 2. 角色

| 角色 | 职责 | 工具白名单 | 输出 |
|---|---|---|---|
| Planner | 判定任务类型、拆步骤、选择路径 | `list_dir`, `read_file`, `search_code` | `Plan` |
| Retriever | 检索代码、读取符号、组装上下文包 | `search_code`, `get_symbol`, `find_references`, `read_file` | `ContextBundle` |
| Coder | 生成 patch，不直接改主目录 | `read_file`, `search_code`, `propose_patch` | `PatchDraft` |
| Tester | 生成 / 运行测试，解析失败原因 | `run_tests`, `read_file` | `TestReport` |
| Reviewer | 对照目标与证据审查 patch | `read_file`, `search_code`, `get_diff` | `ReviewReport` |

Planner 不写代码，Coder 不做评审，Reviewer 不改代码。职责分离是多 Agent 的意义；一个 Prompt 里写五个角色不算。

## 3. 状态机

```text
PENDING
  → PLANNING
  → WAITING_PLAN_APPROVAL
  → RETRIEVING
  → CODING
  → TESTING
  → REVIEWING
      ├── approved → WAITING_DIFF_APPROVAL
      └── rejected → CODING (最多 N 轮)
  → APPLYING
  → COMPLETED

任意状态 → FAILED / CANCELLED
```

默认 `N = 2`（最多两次返工）。超过 N 轮仍不通过，标记 `failed`，返回最后一次 diff、测试输出和评审意见，不假装成功。

## 4. 共享黑板

```json
{
  "run_id": "run-uuid",
  "goal": "为 AuthService.login 生成单元测试并运行",
  "task_type": "test_generation",
  "plan": [
    { "id": "t1", "role": "retriever", "description": "定位 login 与依赖" },
    { "id": "t2", "role": "coder", "description": "生成 pytest 草稿" },
    { "id": "t3", "role": "tester", "description": "在沙箱运行测试" },
    { "id": "t4", "role": "reviewer", "description": "检查覆盖与断言" }
  ],
  "context": {
    "chunks": [],
    "symbols": [],
    "files": []
  },
  "patches": [],
  "test_reports": [],
  "reviews": [],
  "iteration": 0,
  "max_iterations": 2,
  "approvals": {
    "plan": null,
    "diff": null
  },
  "budget": {
    "max_tokens": 60000,
    "used_tokens": 0,
    "max_wall_time_sec": 300
  },
  "status": "planning"
}
```

规则：

- 黑板是唯一事实源；Agent 之间不直接传自然语言消息。
- 每次写入追加 `revision`，便于回放。
- 上下文包只放检索到的 chunk，不把整个仓库塞进去。
- `budget` 超限立即终止，返回部分结果。

## 5. 消息协议

```json
{
  "id": "msg-uuid",
  "run_id": "run-uuid",
  "type": "task.assign",
  "from": "planner",
  "to": "retriever",
  "payload": { "task_id": "t1", "instructions": "..." },
  "refs": { "blackboard_revision": 3 },
  "created_at": "2026-10-28T08:00:00Z"
}
```

消息类型：

```text
task.assign        分配任务
task.result        返回结果
review.request     请求评审
review.verdict     评审结论
approval.required  需要人工审批
approval.granted   人工通过
approval.rejected  人工拒绝
run.failed         失败
```

## 6. 工具注册表

```python
@dataclass
class ToolSpec:
    name: str
    description: str
    input_schema: type[BaseModel]
    handler: Callable
    requires_approval: bool = False
    read_only: bool = True
```

工具清单：

| 工具 | 读/写 | 审批 | 说明 |
|---|---|---|---|
| `list_dir` | 读 | 否 | 列工作区目录 |
| `read_file` | 读 | 否 | 读文件，带行号 |
| `search_code` | 读 | 否 | 混合检索 |
| `get_symbol` | 读 | 否 | 符号详情 |
| `find_references` | 读 | 否 | 引用 / 依赖 |
| `propose_patch` | 写（内存） | 否 | 生成 diff，不落盘 |
| `apply_patch` | 写 | 是 | 应用到临时工作区 |
| `run_tests` | 执行 | 是 | 沙箱运行固定命令 |
| `get_diff` | 读 | 否 | 查看当前 diff |
| `clone_repo` | 写 | 是 | P1，克隆公开仓库 |

所有工具通过 `WorkspaceFS` 做路径边界校验；所有写操作记录到 trace。

## 7. 编排循环

```python
async def run(goal: str, workspace: Workspace) -> RunResult:
    board = Blackboard(goal=goal)
    plan = await planner.plan(board)
    board.set_plan(plan)
    await wait_for_approval(board, gate="plan")

    context = await retriever.collect(board)
    board.set_context(context)

    for iteration in range(board.max_iterations + 1):
        patch = await coder.propose(board)
        board.add_patch(patch)

        test_report = await tester.run(board, patch)
        board.add_test_report(test_report)

        review = await reviewer.review(board, patch, test_report)
        board.add_review(review)

        if review.approved and test_report.passed:
            break

        if iteration >= board.max_iterations:
            board.fail("review_not_passed")
            return board.result()

        board.iteration += 1
        board.add_feedback(review, test_report)

    await wait_for_approval(board, gate="diff")
    await apply_patch(patch)
    return board.result()
```

关键点：

- Planner 只规划，不执行。
- Retriever 只读，不写。
- Coder 只产出 patch，不改主目录。
- Tester 只运行测试，不修改代码。
- Reviewer 只评审，不修改。
- 每次返工都把评审意见和测试错误结构化回灌。

## 8. 人工审批

| 审批点 | 触发 | 用户看到 | 未通过 |
|---|---|---|---|
| `plan` | Planner 产出计划 | 任务拆解、涉及文件、预计步骤 | 修改目标 / 取消 |
| `diff` | Reviewer 通过 + 测试通过 | diff、测试输出、评审意见 | 拒绝 / 要求返工 |

审批结果写入 `agent_runs.result.approvals`，并出现在 trace 中。

## 9. Trace 模型

```text
AgentRun
├── Step 1  planner     plan            tokens / duration / status
├── Step 2  retriever   context_bundle  tool_calls: search_code x3
├── Step 3  coder       patch           tool_calls: read_file x2
├── Step 4  tester      test_report     tool_calls: run_tests x1
├── Step 5  reviewer    review          tool_calls: get_diff x1
└── Step 6  coder       patch (rework)  ...
```

每个 step 记录：

- agent、step_index、status
- input_summary（≤ 500 字）
- output（结构化 JSON）
- tokens_in / tokens_out / cost_usd
- started_at / finished_at
- tool_calls 列表

前端用时间线 + React Flow 展示；点击节点看详情。

## 10. 预算与成本

```json
{
  "max_tokens": 60000,
  "used_tokens": 0,
  "max_wall_time_sec": 300,
  "max_tool_calls": 40
}
```

超限行为：

- token 超限：终止当前 Agent，返回已完成部分，状态 `failed`，原因 `budget_exceeded`。
- 时间超限：同上。
- 工具调用超限：Planner 重新规划一次；仍超限则失败。

## 11. 失败处理

| 失败 | 处理 |
|---|---|
| Planner 输出 schema 不合法 | 重试 1 次；仍失败则 `failed` |
| 检索为空 | 让 Planner 放宽检索词；仍为空则回答“证据不足” |
| Patch 无法应用 | Coder 重做，最多 2 次 |
| 测试环境错误 | 区分“代码失败”和“环境失败”，环境失败不触发返工 |
| Reviewer 一直拒绝 | 达到 N 轮后失败，保留证据 |
| LLM 不可用 | 降级到检索模式；Agent 任务失败但保留 trace |

## 12. 单 Agent 基线

为了论文对比，保留一个 `SingleAgentRuntime`：

```text
一个 Prompt + 检索工具 → 一次生成 → 直接返回 / 生成 patch
```

对比指标：

- 任务成功率
- 平均返工轮数
- 引用支持率
- token 成本
- 端到端时延

同一任务集、同一模型、同一索引快照下运行，结果写入 `benchmark_runs`。

## 13. Prompt 设计约束

1. 每个角色的 system prompt 明确：职责、输入、输出 schema、禁止事项。
2. 输出必须是 JSON，字段由 Pydantic schema 校验。
3. 不得让模型自由调用未授权工具。
4. 引用必须是检索结果中存在的 `file:line`；不存在的引用由 Verifier / 代码校验拒绝。
5. Prompt 版本号写入 `agent_steps.output.prompt_version`，便于复现。

## 14. 答辩可讲点

- 为什么不是“一个 Prompt 里写五个角色”：独立状态、工具白名单、结构化输出、trace span 是四个硬证据。
- 黑板解决了什么：多轮对话中信息衰减、上下文丢失、角色间互相污染。
- 评审-返工回路的价值：用平均返工轮数和成功率证明，不是“看起来更复杂”。
- 人机协同：计划审批和 diff 审批是产品设计，不是能力不足的妥协。
