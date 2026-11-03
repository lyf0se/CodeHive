# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-11-03-G1-fix7-groundedspec` |
| arm | `G1-fix7` |
| agent_mode | `multi` |
| reviewer | `off` |
| spec | `on` |
| approve | `auto` |
| workspace | `examples/sample-java+examples/sample-python` |
| tasks | `agent_tasks_g_fix.json` (v0.4-g-fix) |
| 对话模型 | `qwen/qwen3.8-flash` |
| 角色模型 | `{}` |
| 向量模型 | `qwen-dashscope/text-embedding-v4` |
| prompt_version | `orchestrator-inline-v0.1` |

## 汇总

| 指标 | 值 |
|---|---:|
| 任务数 | 4 |
| 完成数 | 4 |
| 成功率（测试通过 + 已落盘） | 1.0000 |
| 平均返工轮数 | 0.00 |
| tokens 总数 | 32674 |
| 平均耗时 (s) | 32.65 |
| 平均人工介入 | 2.00 |
| 平均 diff 行数 | 53.25 |
| 落盘后测试通过率 | 1.0000 |
| Reviewer 驳回次数 | 0 |
| 测试失败次数 | 0 |
| Reviewer 振荡任务数 | 0 |
| 工具调用总数 | 0 |
| 委派总数 | 0 |
| 预算耗尽任务数 | 0 |
| 平均引用数 | 8.00 |
| 平均步骤数 | 4.00 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| jv-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 29 | 26.61 | 7176 | passed | passed |
| jv-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 24 | 28.62 | 8149 | passed | passed |
| py-hard-003 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 52 | 32.61 | 7383 | passed | passed |
| jv-hard-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 108 | 42.76 | 9966 | passed | passed |

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `e8995e5f-775b-4b9b-b3b4-421c07f22f2f` |
| `examples/sample-python` | `d8c5be12-d468-45cd-a92c-6a36f1ac3fd4` |

## Agent Run ID

- `jv-bug-001`: `ff771b4f-ca22-46e4-a81f-5996eb5689bf`
- `jv-test-001`: `3360aca7-4069-4369-96ef-04e3e6058862`
- `py-hard-003`: `95570d22-cfc2-456c-827c-9eed65713c4b`
- `jv-hard-001`: `b0743d08-5ee1-47ae-b6c9-b1a5cc8ce470`
