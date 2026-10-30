# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-10-30-E-pyref-fix-direct` |
| arm | `direct` |
| agent_mode | `direct` |
| reviewer | `n/a` |
| approve | `auto` |
| workspace | `examples/sample-python` |
| tasks | `pyref_tasks.json` (v0.4) |
| 对话模型 | `qwen/qwen3.8-flash` |
| 向量模型 | `qwen-dashscope/text-embedding-v4` |
| prompt_version | `orchestrator-inline-v0.1` |

## 汇总

| 指标 | 值 |
|---|---:|
| 任务数 | 1 |
| 完成数 | 1 |
| 成功率（测试通过 + 已落盘） | 1.0000 |
| 平均返工轮数 | 0.00 |
| tokens 总数 | 2582 |
| 平均耗时 (s) | 10.24 |
| 平均人工介入 | 1.00 |
| 平均 diff 行数 | 20.00 |
| 落盘后测试通过率 | 1.0000 |
| Reviewer 驳回次数 | 0 |
| 测试失败次数 | 0 |
| Reviewer 振荡任务数 | 0 |
| 工具调用总数 | 0 |
| 委派总数 | 0 |
| 预算耗尽任务数 | 0 |
| 平均引用数 | 7.00 |
| 平均步骤数 | 3.00 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 20 | 10.24 | 2582 | passed | passed |

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-python` | `c2a0030f-2d48-46c9-a97b-a86f9521718c` |

## Agent Run ID

- `py-ref-001`: `ab0e9477-4257-4d0c-87de-d56482b58c34`
