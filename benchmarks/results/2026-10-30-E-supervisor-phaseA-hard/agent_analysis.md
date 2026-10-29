# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-10-30-E-supervisor-phaseA-hard` |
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
| tokens 总数 | 83883 |
| 平均耗时 (s) | 109.17 |
| 平均人工介入 | 0.67 |
| 平均 diff 行数 | 80.33 |
| 落盘后测试通过率 | 0.6667 |
| Reviewer 驳回次数 | 0 |
| 测试失败次数 | 0 |
| Reviewer 振荡任务数 | 0 |
| 工具调用总数 | 27 |
| 委派总数 | 6 |
| 预算耗尽任务数 | 1 |
| 平均引用数 | 7.67 |
| 平均步骤数 | 18.00 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-hard-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 9 | 2 | 0 | - | 1 | 115 | 127.46 | 28596 | passed | passed |
| py-hard-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 6 | 1 | 0 | - | 1 | 52 | 50.68 | 15377 | passed | passed |
| jv-hard-001 | feature | failed | 0 | 0 | 0 | 0 | 0 | 12 | 3 | 1 | - | 0 | 74 | 149.38 | 39910 | failed | - |

## 失败记录

- `jv-hard-001`: tests_failed_supervisor

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `1832f3e8-08bd-4571-825a-3b06b5171765` |
| `examples/sample-python` | `e1429107-8073-4ff5-ac42-e628efca2483` |

## Agent Run ID

- `py-hard-001`: `a47929f7-1536-446a-998e-24f212f77293`
- `py-hard-002`: `b16d230b-589a-4fa7-96bc-e98bb4d56824`
- `jv-hard-001`: `570343ec-d43f-47af-8596-0f809a05f29c`
