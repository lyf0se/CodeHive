# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-10-29-E-supervisor-smoke3-v05` |
| arm | `supervisor` |
| agent_mode | `supervisor` |
| reviewer | `n/a` |
| approve | `auto` |
| workspace | `examples/sample-python` |
| tasks | `agent_hard_smoke_v04.json` (v0.4-smoke) |
| 对话模型 | `qwen/qwen3.7-plus` |
| 向量模型 | `qwen/qwen3.7-text-embedding` |
| prompt_version | `orchestrator-inline-v0.1` |

## 汇总

| 指标 | 值 |
|---|---:|
| 任务数 | 1 |
| 完成数 | 0 |
| 成功率（测试通过 + 已落盘） | 0.0000 |
| 平均返工轮数 | 0.00 |
| tokens 总数 | 52200 |
| 平均耗时 (s) | 101.53 |
| 平均人工介入 | 0.00 |
| 平均 diff 行数 | 119.00 |
| 落盘后测试通过率 | 0.0000 |
| Reviewer 驳回次数 | 0 |
| 测试失败次数 | 0 |
| Reviewer 振荡任务数 | 0 |
| 工具调用总数 | 12 |
| 委派总数 | 1 |
| 预算耗尽任务数 | 1 |
| 平均引用数 | 6.00 |
| 平均步骤数 | 24.00 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-hard-001 | feature | failed | 0 | 0 | 0 | 0 | 0 | 12 | 1 | 1 | - | 0 | 119 | 101.53 | 52200 | patch_failed | - |

## 失败记录

- `py-hard-001`: tests_failed_supervisor

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-python` | `e1429107-8073-4ff5-ac42-e628efca2483` |

## Agent Run ID

- `py-hard-001`: `862fbee6-32e1-40e9-b408-5972508425ec`
