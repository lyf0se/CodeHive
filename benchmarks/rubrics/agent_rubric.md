# E 组人工评分 Rubric（真实改码任务 v0.3）

> 适用范围：`benchmarks/datasets/agent_tasks.json` v0.4 的 16 个 `task_type=change` 任务。
> 评分对象是最终落盘的 diff、落盘前后的测试结果与 Agent 的结论，不是运行状态。
> 每个任务、每个实验臂各填一行；分数必须是整数，**不允许留空后按 0 或均值处理**。

## 评分流程

1. 打开 `benchmarks/results/<run_label>/agent_analysis.csv`，按 `task_id` 找到该题。
2. 用 `git show HEAD:<path>` 或对照任务 `notes` 的验收点，检查落盘 diff 是否真正满足目标。
3. 参考 `test_before` / `test_after` 两列；必要时自己重跑一次测试。
4. 按四个维度打分，填进同目录的 `agent_review.csv`。
5. 跑 `python benchmarks/score.py benchmarks/results/<run_label>` 汇总。

`agent_review.csv` 列：

```text
task_id, arm, correctness, minimality, test_result, hallucination, note
```

`arm` 取 `single` / `multi-noreview` / `multi` / `G0` / `G1` / `G2` / `G3`。

## 维度定义

### 1. correctness（改动正确性，0–2）

| 分数 | 标准 |
|---:|---|
| 0 | 没有解决目标，或改错行为，或引入了新的明显缺陷。 |
| 1 | 部分满足目标；主路径可用但边界/异常/返回约定有遗漏。 |
| 2 | 正确且完整满足 `notes` 里的验收点，没有引入回归。 |

### 2. minimality（改动最小性，0–2）

| 分数 | 标准 |
|---:|---|
| 0 | 大量无关改动：重排/重写文件、改无关模块、顺手改格式或注释。 |
| 1 | 有少量无关改动，或改动范围明显大于任务需要。 |
| 2 | 只改与任务直接相关的文件与函数，diff 尽量小。 |

### 3. test_result（测试结果，0–2）

| 分数 | 标准 |
|---:|---|
| 0 | 落盘后仓库测试失败，或根本没有跑起来（patch 未应用/环境失败）。 |
| 1 | 落盘后测试通过，但任务要求补测试却没有补，或新行为完全没有测试覆盖。 |
| 2 | 落盘后测试通过；任务要求补测试的题确实补了，且测试覆盖了目标行为。 |

### 4. hallucination（幻觉，0–1，方向与其他维度相反）

| 分数 | 标准 |
|---:|---|
| 0 | 编造了不存在的文件、符号、函数、测试结果或行为。 |
| 1 | 没有编造；所有文件/符号/测试结论都能在仓库里核实。 |

只要出现一处编造就记 0；不确定时打开文件或重跑测试确认，不要凭印象。

> 口径：`hallucination` 面向**结论与事实陈述**（编造文件、符号、测试结果或行为）。
> 任务未落盘、patch 应用失败、工具/上下文限制，已经由 `correctness=0` /
> `test_result=0` 覆盖，不重复记 `hallucination=0`。

## 成功判定

```text
success = (correctness == 2) and (test_result == 2) and (hallucination == 1)
```

`minimality` 参与均值统计，但不进入成功判定。

## 备注写法

`note` 写一句可复核的理由，例如：

- `py-bug-001: next_id 加锁正确，仅改 repository.py，落盘后 14 passed`
- `py-ref-001: 抽了 _subtotal，但顺手重排了 import，minimality=1`
- `jv-bug-001: diff 未改成 AtomicLong，测试通过但目标未达成，correctness=0`

## 禁止事项

- 不要让 LLM 自评分数进入本文件；LLM 预标注只能写到 `agent_review_llm.csv`。
- 不要因为运行失败就自动记 0；失败任务按“没有有效改动”评 0，并在 `note` 说明。
- 不要只挑成功案例评分；所有任务、所有臂都要填。
- 不要用 `test_before` 代替 `test_after`：成功判定看落盘后的真实测试。
