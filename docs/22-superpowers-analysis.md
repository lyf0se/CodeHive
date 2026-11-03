# 22 · Superpowers 方法论分析

> 版本：v0.1 · 2026-11-02
> 对象：**obra/superpowers**（Jesse Vincent / Prime Radiant 的 agentic skills 方法论）
> 目的：判断它对 CodeHive 的多智能体协同设计有什么可借鉴、哪些不该照搬，并给出可实验的落地路径。

## 1. 参考来源

- 仓库与 README：<https://github.com/obra/superpowers>
- 核心 skill：
  - `subagent-driven-development`：<https://github.com/obra/superpowers/blob/main/skills/subagent-driven-development/SKILL.md>
  - `writing-plans`：<https://github.com/obra/superpowers/blob/main/skills/writing-plans/SKILL.md>
  - `requesting-code-review`：<https://github.com/obra/superpowers/blob/main/skills/requesting-code-review/SKILL.md>
- 第三方导读：
  - <https://walma.ai/en/guides/skills/claude-superpowers>
  - <https://ai-trove.com/en/superpowers>
- 原始发布说明：<https://blog.fsck.com/2025/10/09/superpowers/>

读取日期：2026-11-02。Superpowers 迭代较快，具体 skill 名称与流程可能变化；本文只讨论截至该日期的设计。

## 2. 它是什么，不是什么

### 2.1 七步主流程

| 步骤 | Skill | 产出 |
|---|---|---|
| 1 | `brainstorming` | 需求澄清、设计文档或对话内确认 |
| 2 | `using-git-worktrees` | 隔离分支 / 工作树、干净测试基线 |
| 3 | `writing-plans` | 2–5 分钟粒度的实施计划，含文件、接口、验证 |
| 4 | `subagent-driven-development` 或 `executing-plans` | 代码实现 |
| 5 | `test-driven-development` | RED-GREEN-REFACTOR |
| 6 | `requesting-code-review` | 对照计划的评审结论 |
| 7 | `finishing-a-development-branch` | 合并 / PR / 保留 / 丢弃 |

另有 `systematic-debugging`、`verification-before-completion`、`dispatching-parallel-agents`、`receiving-code-review`、`writing-skills`、`diagnosing-superpowers` 等支撑技能。它的组织方式是“技能按场景组合”，不是一条写死的流水线。

### 2.2 三个结构性选择

1. **Controller-worker，不是 agent 圆桌。**
   Controller 负责拆任务、派发、审查、记账；worker 只拿到“任务 brief + 接口 + 约束”，返回“状态 + commit + 报告”。worker 不继承主会话历史，也不互相聊天。
2. **文件和 git 是协作介质。**
   spec、plan、task brief、report、review package、ledger 都落成文件；agent 之间的交接靠这些工件，而不是靠把聊天记录粘来粘去。
3. **流程是强制的。**
   README 的原话是 “Mandatory workflows, not suggestions.” 技能会在对应场景自动触发，而不是等模型想起来。

### 2.3 它不是什么

- **不是编排框架**：没有共享黑板、消息总线、状态机、运行时预算或工具注册表；这些是 CodeHive 的强项。
- **不是产品运行时**：它假设一个有能力的人类搭档、一个支持 skills / subagents / worktrees / hooks 的 harness，以及一个可运行的测试基线。
- **不是免费的**：需求澄清、计划、失败测试、逐任务评审都要花 token；简单任务上流程成本明显。
- **不是“多 agent 一定更好”的证明**：它自己就提供便宜的 `executing-plans` 路径，并明确说逐任务子代理是 “most thorough” 也最贵。

### 2.4 值得记住的几句话

| 原话 | 含义 | 对 CodeHive 的启示 |
|---|---|---|
| “Mandatory workflows, not suggestions.” | 流程靠触发和约束，不靠模型自觉 | 能落到状态机 / schema 的，就不要只写进 prompt |
| “A plan is the set of decisions the implementer cannot make alone.” | 计划是“实现者无法独自决定的事”，不是步骤清单 | Planner 应输出文件、接口、验收，而不是泛泛的 3–5 步 |
| “They should never inherit your session's context or history.” | 子代理的上下文要精确构造 | 子代理只拿任务 brief + 相关接口，不拿主会话全文 |
| “Controllers that lost their place have re-dispatched entire completed task sequences — the single most expensive failure observed.” | 压缩后丢失进度会重做已完成任务 | run 级 ledger 比对话摘要更可靠 |
| “Turn count beats token price.” | 便宜模型可能多跑几轮，总成本反而更高 | 模型路由要按总成本评估，而不是只看单价 |
| “Rulings, not stalls.” | 执行中遇到歧义，自主裁决并记录，不要停摆 | supervisor 需要“裁决日志”，而不是每步问人 |

## 3. 与 CodeHive 的同构对照

### 3.1 已经同构的部分

| Superpowers 机制 | CodeHive 现状 | 判断 |
|---|---|---|
| 技能按需加载、frontmatter、`context: fork` | [15-agent-harness.md](15-agent-harness.md) §2.2 的技能注册表 | 已经同构 |
| 子代理隔离子上下文、只回摘要 | `run_subagent`（≤6,000 字符）、supervisor 子代理（≤2,000 字符） | 已经同构 |
| 每任务评审 + 返工回路 | [change.py](../backend/app/agents/change.py) 的 Coder → Tester → Reviewer，`MAX_REWORK=2` | 已经同构，且多了振荡熔断 |
| blocking / suggestions 分离 | `PATCH_REVIEW_PROMPT` 与 `_split_soft_issues` | 已经同构 |
| 人工审批 | plan / diff 两个 gate，未审批不落盘 | 比 Superpowers 更严格 |
| 证据链 | `file:line` 引用校验、沙箱真实测试、Trace | 比 Superpowers 更强 |

CodeHive 的形态是“运行时强制执行”，Superpowers 的形态是“prompt + 文件约束”。前者更适合产品化；差距不在角色数量，而在**工件与证据**。

### 3.2 术语映射

| Superpowers | CodeHive 对应 | 说明 |
|---|---|---|
| Spec | 待新增 `Spec` | 目标、非目标、验收标准、约束、review focus |
| Plan | `AgentRun.plan` / `PlanStep` | 需要从 `title/agent/detail` 扩到文件、接口、测试 |
| Task brief | 待新增 `TaskBrief` | 单任务的最小上下文，不携带会话历史 |
| Implementer report | `AgentStep.output` / 报告工件 | 状态、commit、测试摘要、遗留问题 |
| Review package | 待新增 `ReviewPackage` | commit 列表 + diff stat + 完整 diff |
| Ledger | 待新增 `run_ledger` | 任务状态、BASE/HEAD、评审结论、裁决 |
| Ruling | 待新增 decision log | 自主裁决及其代价 |
| Worktree | 临时副本 / 未来 git worktree | CodeHive 当前用 `copytree` 做测试隔离 |

### 3.3 真正的差距

1. **没有 Spec 工件**：Planner 只产出 3–5 个步骤，Reviewer 没有可对照的验收标准。
2. **Plan 不够“接口级”**：没有文件清单、consumes/produces、测试命令。
3. **Reviewer 证据不对称**：Coder 能看到命中文件原文，Reviewer 只看到截断的 diff 和测试结果。
4. **没有 run 级 ledger / 恢复**：`AgentRun` / `AgentStep` 已落库，但异常后直接标失败，压缩只处理对话。
5. **没有按角色模型路由**：`LLMGateway` 所有调用共用一个 `config.llm_model`。
6. **过程诊断与技能评测不足**：有 Trace 和 F 组，但没有“为什么这次 run 失败”的自动诊断，也没有 skill 触发 eval。

## 4. 值得借鉴的六个点

### 4.1 Spec 先行：先写验收标准，再拆步骤

**现状**：`PLAN_PROMPT` 只要求 3–5 个步骤，字段是 `title / agent / detail`；`_heuristic_plan` 更笼统。Reviewer 只拿到 goal、diff、测试结果，没有 spec 可对照。

**借鉴**：`brainstorming` 先把目标、非目标、约束问清楚；`writing-plans` 明确说计划是实现者无法独自决定的事；评审时对照 spec 判断符合性。

**建议**：在 Plan 之前增加 `Spec` 工件：

```yaml
goal: 一句话说明要改变什么行为
non_goals:
  - 明确不做什么，防止范围蔓延
acceptance:
  - behavior: 可观察的行为变化
    test: 证明它的测试或命令
constraints:
  - 版本、依赖、命名、平台、兼容性
likely_files:
  create: []
  modify: []
  tests: []
review_focus:
  - input_or_condition: 测试覆盖不到、但最可能出问题的输入
    expected: 合理行为
```

歧义用现有的 `ask_user` 解决。这个工件同时给 Coder 和 Reviewer 提供依据，是**解决 Reviewer 负收益的最高杠杆改动**。

**预期**：Coder 不再“猜需求”；Reviewer 从“凭感觉评审”变成“对照验收标准评审”；误报率下降。

### 4.2 Plan 写到接口级，并用索引做确定性校验

**现状**：`PlanStep` 只有 `title / agent / detail / status`。对 Coder 来说，这不足以确定改哪个文件、用什么签名、跑什么测试。

**借鉴**：`writing-plans` 要求每个任务写明精确文件路径、接口签名、验证命令；计划自检覆盖 spec 覆盖、步骤扫描、类型一致性、review focus、篇幅比例。

**建议**：扩展 PlanStep：

```json
{
  "id": "t1",
  "title": "为 AuthService.login 增加失败计数",
  "agent": "coder",
  "files": {
    "create": [],
    "modify": ["app/auth/service.py"],
    "test": ["tests/test_auth_service.py"]
  },
  "interfaces": {
    "consumes": ["AuthService.login(email: str, password: str) -> Session"],
    "produces": ["AuthService.login(...) raises LoginLocked after 5 failures"]
  },
  "steps": [
    {"action": "写失败测试", "verify": "pytest tests/test_auth_service.py::test_lockout -q"},
    {"action": "实现计数与锁定", "verify": "pytest tests/test_auth_service.py -q"}
  ],
  "test_command": "pytest tests/test_auth_service.py -q",
  "acceptance": ["第 5 次失败后返回 423"]
}
```

CodeHive 有一个 Superpowers 没有的优势：**代码知识库**。可以用索引做确定性校验，而不是再派一个 LLM 自检：

- 计划里的文件是否存在，或明确标记为新建；
- 引用的符号是否存在、签名是否匹配；
- 测试命令是否在工作区可用；
- 改动文件是否在检索命中范围内，超出则要求补充上下文。

这属于“process as code”，比 prompt 约束可靠。

### 4.3 让 Reviewer 拿到和 Coder 对称的证据

**现状**：Coder 能拿到命中文件的前 4 个、每个 9,000 字符的原文；Reviewer 只拿到 `diff[:12000]` + 测试结果 + 上一轮意见。[06-multi-agent.md](06-multi-agent.md) 写 Reviewer 有 `read_file / search_code / get_diff` 工具，但 `_review_patch` 是一次 `gateway.complete`，没有工具循环。这是文档与实现的落差，也是评审误判的合理来源。

**借鉴**：task reviewer 拿到三样东西：同一个 task brief、实现者报告、review package（commit 列表 + stat + 完整 diff），外加全局约束；每条 finding 必须指向 diff 具体位置或测试输出；只有 Critical / Important 才阻塞。

**建议**：

1. Reviewer 至少拿到 `Spec/Plan` + 与 Coder 相同的变更文件原文；
2. 或者给 Reviewer 一个只读工具循环，让它自己查看上下文；
3. 把 `ReviewReport` 拆成 `spec_compliance` 和 `code_quality` 两个 verdict；
4. 增加 `severity` 与 `evidence` 字段，只有 Critical / Important 阻塞；
5. 对 `blocking_issues` 做确定性校验：必须包含 diff 行号或测试输出片段，否则降级为 suggestion。

```json
{
  "spec_compliance": "pass|revise",
  "code_quality": "pass|revise",
  "findings": [
    {
      "severity": "critical|important|minor",
      "issue": "具体问题",
      "evidence": "diff:app/auth/service.py:42 或 test output 片段",
      "suggestion": "最小修复方向"
    }
  ],
  "verdict": "pass|revise"
}
```

E 组 v0.4 里 7 次驳回有 2 次把可用改动拦在门外（[09-evaluation.md](09-evaluation.md) §16.3）。这不是“评审不够严”，而是“评审证据不足 + 严重度不分”。先修这个，比再加一轮评审更可能把 Reviewer 从负收益拉回正收益。

### 4.4 Ledger + 断点恢复

**现状**：`AgentRun / AgentStep / blackboard` 已经落库，这比文件账本更强；但没有 run 级恢复：`launch_run` 捕获异常后直接标 `FAILED`，压缩只处理对话消息，不处理 run 状态。

**借鉴**：Superpowers 用 `progress.md` 记录任务号、BASE/HEAD commit、状态、报告路径、评审结论、裁决；并明确说压缩后丢失账本会导致“重新派发整个已完成任务序列”。

**建议**：增加 `run_ledger` 表或每 run 一个 JSON 工件：

```json
{
  "run_id": "run-uuid",
  "plan_version": "v1",
  "tasks": [
    {
      "id": "t1",
      "status": "done",
      "base": "abc1234",
      "head": "def5678",
      "brief": "artifacts/t1-brief.md",
      "report": "artifacts/t1-report.md",
      "review": "artifacts/t1-review.md",
      "rulings": [
        {"decision": "复用现有 AuthError", "why": "避免新增异常类型", "cost_if_wrong": "需要改两处捕获"}
      ]
    }
  ]
}
```

恢复时读 ledger + `git log`，而不是依赖模型记忆：已完成且 commit 存在的任务跳过，只重派未完成或报告缺失的任务。

**预期**：崩溃/压缩后的重复执行率下降；论文可以报告“强制压缩后的恢复成功率 / 重复执行率”。

### 4.5 按角色做模型分层

**现状**：`LLMGateway` 所有调用都使用同一个 `config.llm_model`（见 [gateway.py](../backend/app/agents/gateway.py)）。

**借鉴**：Superpowers 建议按角色选“能胜任的最小模型”：

- 机械实现（单文件、spec 完整）用便宜模型；
- 集成/判断任务用中档；
- 架构、最终评审用最强模型；
- 显式指定模型，否则子代理默认继承主会话模型，往往是最贵的那档；
- 用总成本评估，而不是只看单价——便宜模型可能多跑 2–3 倍轮次。

**建议**：增加按角色的模型配置：

```yaml
roles:
  planner: strong
  retriever: cheap
  coder: mid
  tester: cheap
  reviewer: strong
```

**预期**：直接针对 supervisor 的 3.9 倍 token 成本（[09-evaluation.md](09-evaluation.md) §16.3）。可以把检索、摘要、机械 Coder 降到便宜模型，Planner / Reviewer 保留强模型，再测总成本和成功率。

### 4.6 过程诊断 + 技能评测

**现状**：CodeHive 有 Trace、blackboard、`rework_history`，但失败原因仍靠人看；技能只有前端触发和 F 组整体评测，没有“该不该触发 / 触发后有没有用”的单独评估。

**借鉴**：

- `diagnosing-superpowers` 读取会话记录，按行级证据解释“为什么 skill 没触发 / 为什么 agent 偏离计划”。
- `writing-skills` + 独立 eval harness：技能本身也要测试触发准确率和行为效果。

**建议**：增加 `diagnose_run` 工具/技能，读取 `AgentStep` 序列并自动分类：

```text
reviewer_false_block
patch_context_mismatch
budget_exhausted
retrieval_empty
skill_misfire
plan_vague
```

技能侧增加触发 eval：给一个任务，检查该不该调用某个 skill、调用后结果是否变好。CodeHive 的 skill registry 已有 `description`，具备做触发评测的基础。

**预期**：Trace 从“展示”变成“诊断”；失败分类表可以直接进论文。

## 5. 不建议照搬的五个点

### 5.1 默认“每任务一个新子代理”

Superpowers 自己说这是 “most thorough”，但也明确给了便宜的 `executing-plans` 路径。CodeHive 的 16 道任务规模小、耦合高，E 组数据也是固定流水线更好：multi-noreview 0.9375 vs supervisor 0.8125，后者 3.9 倍 token。**新子代理适合独立、长上下文、需要隔离污染的任务，不适合作为默认编排。**

### 5.2 把 Reviewer 当成质量万能药

E 组 v0.4：multi 0.875 < multi-noreview 0.9375，且多花 38% token。问题不在“少了一道评审”，而在“评审者拿不到足够证据、严重度不分”。先修证据和严重度，再决定要不要保留 Reviewer；不要用“再加一个 reviewer”解决 reviewer 的问题。

### 5.3 强制 TDD / “先于测试写的代码要删除”

这个规则对绿地项目很有效，对遗留代码、没有测试基础设施的仓库、以及 benchmark 任务都过于绝对。CodeHive 的 Tester 目前是“跑仓库已有测试”，测试生成是独立能力。把 TDD 做成一个 `/tdd` 模式或技能，作为 P1 实验，而不是所有 change 任务的硬门槛。

### 5.4 自动触发 / “mandatory workflows”

CodeHive 的技能是显式 `/name` 调用，可预测、上下文成本可控。Superpowers 靠 description 自动触发，威力大但会误触发——它自己需要 `diagnosing-superpowers` 来排查“该触发没触发 / 不该触发却触发”。对产品来说，**推荐 chip + 用户确认**通常比硬自动触发更合适；至少要先有触发 eval。

### 5.5 连续执行、不停下来确认

Superpowers 在计划批准后要求 controller 连续执行，不要反复问“要不要继续”。这和 CodeHive 的 D09（写文件、执行命令、合并变更必须人工审批）冲突。可以借鉴它的**边界**：run 内部遇到歧义自己裁决并记录，plan / diff 两个人审 gate 永远保留；不可逆、安全敏感、工作区外副作用、计划崩坏这四类才停。

### 5.6 把 worktree 当成普遍前提

Superpowers 的 `using-git-worktrees` 假设项目是 Git 仓库。CodeHive 的 D04 支持本地非 Git 目录，不能强制这一前提。如果引入 worktree，应按“有 `.git` 就用 worktree，否则回退临时副本”的条件策略，而不是全局替换 `copytree`。

## 6. 落地优先级

| 顺序 | 改动 | 目标 | 验收 |
|---|---|---|---|
| P0 | Spec 工件 + Reviewer 证据对称 + blocking 引用校验 | 直接针对 Reviewer 负收益，成本最低 | G2 的 false-block rate 下降，成功率不低于 G0 |
| P1 | run ledger + 按角色模型分层 | 抗压缩/崩溃，压 supervisor 成本 | 压缩后恢复成功；总 token 下降且成功率不降 |
| P2 | Plan schema 的索引校验 + `diagnose_run` + skill 触发 eval | 让过程可测量、可诊断 | 失败分类覆盖率、技能触发准确率 |

顺序的理由：当前瓶颈不是“流程太少”，而是“评审者没有足够证据却拥有否决权”。先补证据，再谈加流程；否则很容易复现 0.875 的结果。

## 7. 实验设计（G 组）

沿用 E 组的四臂结构，新增 G 组：

| 臂 | 改动 | 对照目的 |
|---|---|---|
| G0 | 当前 multi-noreview | 基线 0.9375 |
| G1 | + Spec/Plan 工件，不加新角色 | 规格是否提升 Coder 成功率 |
| G2 | + 证据对称的两阶段 Reviewer（spec/quality + severity + 引用校验） | Reviewer 能否转正 |
| G3 | + 模型分层 + ledger | 成本与恢复能力 |

指标：

- 任务成功率；
- token 与端到端时延；
- **false-block rate**：Reviewer 驳回但人工判定可用的比例；
- 平均返工轮数；
- plan 符合率：实际改动与计划文件/接口的匹配度；
- 强制压缩后的恢复成功率 / 重复执行率。

四个假设对应论文的 RQ2 / RQ3：

- H1：Spec 工件在不增加角色的情况下提升成功率；
- H2：证据对称 + 严重度能让 Reviewer 从负收益转正；
- H3：模型分层降低 supervisor 总成本而不降成功率；
- H4：ledger 降低压缩后的重复执行率。

判定规则：

- G1 成功率高于 G0 且 token 相近 → 采纳 Spec/Plan 工件；
- G2 成功率高于 G0 且 false-block 下降 → Reviewer 默认开启；
- G3 成本下降且成功率不降 → 采纳模型分层与 ledger；
- 三者都没有超过 G0 → 保留固定流水线，把工件只用于审计与 UX，并如实报告负结果。

边界：E 组 v0.4 是 16 题、每臂一次，差异 1–3 道题不足以宣称统计显著（[09-evaluation.md](09-evaluation.md) §16.5）。G 组至少每臂重复 2–3 次，再下结论。

## 8. 如果用于开发 CodeHive 本身

如果“多智能体协同开发”指的是用多个 coding agent 开发 CodeHive，而不是产品运行时，Superpowers 可以直接作为开发流程使用。建议只取四块，不要全量强制：

- `writing-plans`：大重构前把任务拆到接口级；
- `subagent-driven-development` / `dispatching-parallel-agents`：独立模块并行；
- `test-driven-development` + `requesting-code-review`：改核心链路时用；
- `using-git-worktrees` + ledger：多会话并行时最有用。

注意两点：

1. 它会和 CodeHive 自己的 `AGENT.md` / skills 争夺“流程所有权”。最好明确：Superpowers 只用于开发过程，不改变产品内的技能体系。
2. token 成本是真实的。小修小补直接跳过；大任务再用完整流程。

## 9. 结论

Superpowers 值得学的是**“让每个 agent 拿到刚好够用的上下文，并让每一步留下可验证的工件”**；不值得学的是**“用更多 agent、更多流程解决质量问题”**。

对 CodeHive 来说，最优先的不是增加角色或评审轮次，而是把现有流水线的证据链补齐：

1. 用 `Spec` 给 Reviewer 一个可对照的验收标准；
2. 让 Reviewer 拿到与 Coder 对称的文件证据；
3. 用 `severity + evidence` 约束 blocking，降低误报；
4. 用 run ledger 对抗压缩与崩溃；
5. 用按角色模型路由压成本；
6. 用 `diagnose_run` 把 Trace 变成可诊断的失败分类。

这些改动不改变 CodeHive 的“固定分工 + 共享黑板 + 人工审批”主线，却能把它从“能跑的多智能体”推进到“可验证、可恢复、可解释的多智能体”。

## 10. 实施状态（2026-11-02）

P0 已落地：

- Planner 生成并持久化 `Spec`（`run.result.spec` + 黑板），PlanStep 支持 `files / interfaces / test_command / acceptance`；
- Reviewer 输入加入 Spec、Plan 与变更文件原文，输出 `spec_compliance / code_quality / findings`；
- blocking 必须有 `path:line` 或测试输出证据，否则降级为 suggestion；
- Run Detail 页展示 Spec 与结构化评审。

P1 已落地（2026-11-02）：

- run ledger 写入 `AgentRun.result.ledger`，记录 phase / iteration / BASE/HEAD /
  tasks / events / rulings / resume_count；
- failed run 支持 `POST /api/agent-runs/{run_id}/resume`，change / review 任务
  复用已有 patch，跳过 coder，重跑 tester / reviewer；
- `LLM_ROLE_MODELS` 按角色覆盖模型，planner / analyzer / coder / reviewer /
  supervisor / chat 等调用已接入；
- Run Detail 展示 ledger 与 Resume 按钮，Settings → AI 模型展示角色模型映射。

P2（Plan 索引校验、`diagnose_run`、skill 触发 eval）尚未实施。

G 组首轮已跑（2026-11-02，audit，每臂 1 次）：自动成功率 G0 0.9375 / G1 0.9375 /
G2 0.8750 / G3 0.8125；rubric 预标注 G0 0.8750 / G1 0.8125 / G2 0.8750 /
G3 0.8125。人工复核完成 12 条边界案例：10 条一致，2 条 minimality 调整；
`py-hard-003` 为 infra-limited，剔除后 G0/G2 0.9333、G1/G3 0.8667。
Reviewer 的拦截结论成立，但没有提升最终 rubric 成功率，成本为 3.2–3.4 倍；
详细口径见 [09-evaluation.md](09-evaluation.md) §23。

第二轮（r2，automatic）G0/G1 0.8125、G2 0.6875、G3 0.7500，方差显著；
失败以 `patch_failed` 为主，说明 coder 上下文不足是当前瓶颈。已修
coder 文件上下文与 Reviewer spec 约束，并加入 Planner grounding（检索候选文件
+ 代码片段后再生成 Spec）。修复后完整 16 题复测：G0–G3 自动成功率全部 16/16；
正式 rubric G0 0.9375、G1 1.0000、G2 0.9375、G3 1.0000；唯一失败项是
G0/G2 的 `jv-hard-002`（缺 `shipOrder`）。默认建议 spec on + reviewer off。
2026-11-03 用当前 Spark x2.6 配置复测：G0/G1 正式 rubric 0.8750、G2 0.9375；
G2 自动 1.0 但 Reviewer 漏掉 `py-hard-001` 的半实现，且 Spark 更慢更贵。
qwen 结果仍作为主实验，Spark 仅作为额度约束下的运行配置。
Spark 失败项修复后 targeted：`py-ref-001` / `jv-hard-001` 通过；`py-hard-001`
仍因 Spark 写错测试期望（算术错误）失败。详见 [09-evaluation.md](09-evaluation.md) §23.13。
