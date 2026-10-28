# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-10-29-E-multi-noreview-v05-hard` |
| arm | `multi-noreview` |
| agent_mode | `multi` |
| reviewer | `off` |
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
| 完成数 | 3 |
| 成功率（测试通过 + 已落盘） | 1.0000 |
| 平均返工轮数 | 0.33 |
| tokens 总数 | 26033 |
| 平均耗时 (s) | 40.48 |
| 平均人工介入 | 2.00 |
| 平均 diff 行数 | 84.33 |
| 落盘后测试通过率 | 1.0000 |
| Reviewer 驳回次数 | 0 |
| 测试失败次数 | 1 |
| Reviewer 振荡任务数 | 0 |
| 工具调用总数 | 0 |
| 委派总数 | 0 |
| 预算耗尽任务数 | 0 |
| 平均引用数 | 8.00 |
| 平均步骤数 | 4.67 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-hard-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 112 | 36.42 | 6594 | passed | passed |
| py-hard-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 52 | 26.34 | 5183 | passed | passed |
| jv-hard-001 | feature | completed | 1 | 1 | 1 | 0 | 1 | 0 | 0 | 0 | tests | 2 | 89 | 58.68 | 14256 | passed | passed |

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `1832f3e8-08bd-4571-825a-3b06b5171765` |
| `examples/sample-python` | `e1429107-8073-4ff5-ac42-e628efca2483` |

## Agent Run ID

- `py-hard-001`: `cd003a2f-d89c-42f9-bd93-c32095359c8a`
- `py-hard-002`: `6c497496-7094-4f57-9b8e-9495f669daf2`
- `jv-hard-001`: `dd3b098b-786e-418a-a9ba-49e456fbde0e`
