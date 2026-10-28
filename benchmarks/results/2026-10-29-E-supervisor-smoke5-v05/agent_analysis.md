# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-10-29-E-supervisor-smoke5-v05` |
| arm | `supervisor` |
| agent_mode | `supervisor` |
| reviewer | `n/a` |
| approve | `auto` |
| workspace | `examples/sample-python` |
| tasks | `agent_hard_py_v04.json` (v0.4-hard-py) |
| 对话模型 | `qwen/qwen3.7-plus` |
| 向量模型 | `qwen/qwen3.7-text-embedding` |
| prompt_version | `orchestrator-inline-v0.1` |

## 汇总

| 指标 | 值 |
|---|---:|
| 任务数 | 2 |
| 完成数 | 1 |
| 成功率（测试通过 + 已落盘） | 0.5000 |
| 平均返工轮数 | 0.00 |
| tokens 总数 | 66812 |
| 平均耗时 (s) | 121.02 |
| 平均人工介入 | 0.50 |
| 平均 diff 行数 | 29.00 |
| 落盘后测试通过率 | 0.5000 |
| Reviewer 驳回次数 | 0 |
| 测试失败次数 | 0 |
| Reviewer 振荡任务数 | 0 |
| 工具调用总数 | 19 |
| 委派总数 | 3 |
| 预算耗尽任务数 | 1 |
| 平均引用数 | 8.00 |
| 平均步骤数 | 18.00 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-hard-001 | feature | failed | 0 | 0 | 0 | 0 | 0 | 12 | 2 | 1 | - | 0 | 0 | 189.59 | 49171 | - | - |
| py-hard-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 7 | 1 | 0 | - | 1 | 58 | 52.45 | 17641 | passed | passed |

## 失败记录

- `py-hard-001`: no_patch

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-python` | `e1429107-8073-4ff5-ac42-e628efca2483` |

## Agent Run ID

- `py-hard-001`: `0d0455a3-cf35-4260-8cac-301f08448ae9`
- `py-hard-002`: `f12fb432-75eb-45c8-b19d-90526ace6e66`
