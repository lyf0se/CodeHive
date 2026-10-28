# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-10-29-E-supervisor-v05-hard` |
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
| 完成数 | 0 |
| 成功率（测试通过 + 已落盘） | 0.0000 |
| 平均返工轮数 | 0.00 |
| tokens 总数 | 152933 |
| 平均耗时 (s) | 121.03 |
| 平均人工介入 | 0.00 |
| 平均 diff 行数 | 32.67 |
| 落盘后测试通过率 | 0.0000 |
| Reviewer 驳回次数 | 0 |
| 测试失败次数 | 0 |
| Reviewer 振荡任务数 | 0 |
| 工具调用总数 | 36 |
| 委派总数 | 5 |
| 预算耗尽任务数 | 3 |
| 平均引用数 | 8.00 |
| 平均步骤数 | 23.33 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-hard-001 | feature | failed | 0 | 0 | 0 | 0 | 0 | 12 | 1 | 1 | - | 0 | 0 | 159.48 | 51445 | - | - |
| py-hard-002 | feature | failed | 0 | 0 | 0 | 0 | 0 | 12 | 2 | 1 | - | 0 | 27 | 98.80 | 50352 | failed | - |
| jv-hard-001 | feature | failed | 0 | 0 | 0 | 0 | 0 | 12 | 2 | 1 | - | 0 | 71 | 104.81 | 51136 | failed | - |

## 失败记录

- `py-hard-001`: no_patch
- `py-hard-002`: tests_failed_supervisor
- `jv-hard-001`: tests_failed_supervisor

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `1832f3e8-08bd-4571-825a-3b06b5171765` |
| `examples/sample-python` | `e1429107-8073-4ff5-ac42-e628efca2483` |

## Agent Run ID

- `py-hard-001`: `97a5af14-588e-4411-84f2-035fcd5baafe`
- `py-hard-002`: `574b7f1f-8c2d-4b58-b8f2-33d4c8443802`
- `jv-hard-001`: `28e581b1-0fcb-41e3-8c97-8ade6c50ea28`
