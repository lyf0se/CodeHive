# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-10-29-E-supervisor-v05-hard2` |
| arm | `supervisor` |
| agent_mode | `supervisor` |
| reviewer | `n/a` |
| approve | `auto` |
| workspace | `examples/sample-java+examples/sample-python` |
| tasks | `agent_hard_subset_v04.json` (v0.4-hard-subset) |
| 对话模型 | `qwen/qwen3.7-plus` |
| 向量模型 | `qwen/qwen3.7-text-embedding` |
| prompt_version | `orchestrator-inline-v0.1` |

## 汇总

| 指标 | 值 |
|---|---:|
| 任务数 | 3 |
| 完成数 | 2 |
| 成功率（测试通过 + 已落盘） | 0.6667 |
| 平均返工轮数 | 0.00 |
| tokens 总数 | 117086 |
| 平均耗时 (s) | 126.99 |
| 平均人工介入 | 1.00 |
| 平均 diff 行数 | 34.00 |
| 落盘后测试通过率 | 0.6667 |
| Reviewer 驳回次数 | 0 |
| 测试失败次数 | 0 |
| Reviewer 振荡任务数 | 0 |
| 工具调用总数 | 31 |
| 委派总数 | 5 |
| 预算耗尽任务数 | 2 |
| 平均引用数 | 7.00 |
| 平均步骤数 | 20.00 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-hard-001 | feature | failed | 0 | 0 | 0 | 0 | 0 | 12 | 2 | 1 | - | 0 | 0 | 195.47 | 51275 | - | - |
| py-hard-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 7 | 1 | 0 | - | 1 | 57 | 62.58 | 16610 | passed | passed |
| jv-hard-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 12 | 2 | 1 | - | 2 | 45 | 122.91 | 49201 | passed | passed |

## 失败记录

- `py-hard-001`: no_patch

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `1832f3e8-08bd-4571-825a-3b06b5171765` |
| `examples/sample-python` | `e1429107-8073-4ff5-ac42-e628efca2483` |

## Agent Run ID

- `py-hard-001`: `0f69b561-15f8-4bae-a752-5993354b285b`
- `py-hard-002`: `833a3295-0a66-43a0-b778-f8dc71ab268c`
- `jv-hard-001`: `e167f680-caa9-4c93-ae36-877a20355725`
