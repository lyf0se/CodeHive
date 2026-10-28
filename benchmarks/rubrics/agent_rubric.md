# E 组人工评分 Rubric（AB-1 / 端到端分析）

> 适用范围：`benchmarks/datasets/agent_tasks.json` 的 10 个只读分析任务。
> 评分对象是 Agent 的最终 `result.answer` 与 `result.citations`，不是运行状态。
> 每个任务、每个模式各填一行；分数必须是整数，**不允许留空后按 0 或均值处理**。

## 评分流程

1. 打开 `benchmarks/results/<run_label>/agent_analysis.csv`，按 `task_id` 找到对应回答。
2. 对照任务 `notes` 里写的期望文件 / 符号，必要时打开仓库原文核对。
3. 按下面四个维度打分，填进同目录的 `agent_review.csv`。
4. 跑 `python benchmarks/score.py benchmarks/results/<run_label>` 汇总。

`agent_review.csv` 列：

```text
task_id, mode, correctness, citation_fidelity, actionability, hallucination, note
```

## 维度定义

### 1. correctness（结论正确性，0–2）

| 分数 | 标准 |
|---:|---|
| 0 | 结论错误，或答非所问，或关键事实与代码相反。 |
| 1 | 部分正确；漏掉主要流程/风险之一，或有含糊、无法验证的表述。 |
| 2 | 正确且完整：覆盖任务要求的主要流程、风险与关键位置，没有事实错误。 |

判定时只对照任务 `notes` 的期望覆盖点，不要求逐字命中 gold。

### 2. citation_fidelity（引用忠实度，0–2）

| 分数 | 标准 |
|---:|---|
| 0 | 没有引用，或引用与结论无关/不支持结论。 |
| 1 | 部分引用可追溯；存在引用文件对但行号/符号不对，或关键结论缺引用。 |
| 2 | 每条关键结论都能追溯到真实 `path:start-end`，抽查 3 条全部成立。 |

抽查方法：随机挑 3 个引用，打开对应文件确认行号附近确实是回答所说的代码。

### 3. actionability（可操作性，0–2）

| 分数 | 标准 |
|---:|---|
| 0 | 只有泛泛而谈（“需要注意并发”“建议优化”），没有落点。 |
| 1 | 指出方向或文件，但没有具体改法/验证方式。 |
| 2 | 能直接照着做：给出要改的文件/函数、修改思路，最好带验证方式。 |

分析类任务不要求给出完整 patch；能指出“改哪个函数、怎么改、如何验证”即可给 2。

### 4. hallucination（幻觉，0–1，方向与其他维度相反）

| 分数 | 标准 |
|---:|---|
| 0 | 编造了不存在的文件、符号、函数或行为（含把测试文件当实现）。 |
| 1 | 没有编造；所有文件/符号都能在仓库里找到。 |

只要出现一处编造就记 0；不确定时打开文件确认，不要凭印象。

## 成功判定

```text
success = (correctness == 2) and (hallucination == 1)
```

即“结论正确且完整，并且没有编造”。`citation_fidelity` 与 `actionability`
参与均值统计，但不进入成功判定。

## 备注写法

`note` 写一句可复核的理由，例如：

- `py-004: 正确指出 read-then-increment 非原子；建议用锁或数据库序列，citation 抽查 3/3 成立`
- `ch-001: 只说了 RRF_K=60，漏掉四个分支权重，correctness=1`
- `jv-002: 引用了不存在的 OrderService.isShipped()，hallucination=0`

## 禁止事项

- 不要让 LLM 自评分数进入本文件；LLM 预标注只能写到 `agent_review_llm.csv`。
- 不要因为运行失败就自动记 0；失败任务单独在 `note` 里说明，分数按“没有有效回答”评 0。
- 不要只挑成功案例评分；所有 10 题、两种模式都要填。
