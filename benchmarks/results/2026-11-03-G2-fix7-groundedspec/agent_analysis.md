# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-11-03-G2-fix7-groundedspec` |
| arm | `G2-fix7` |
| agent_mode | `multi` |
| reviewer | `on` |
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
| 平均返工轮数 | 0.25 |
| tokens 总数 | 76306 |
| 平均耗时 (s) | 48.73 |
| 平均人工介入 | 2.00 |
| 平均 diff 行数 | 56.25 |
| 落盘后测试通过率 | 1.0000 |
| Reviewer 驳回次数 | 1 |
| 测试失败次数 | 1 |
| Reviewer 振荡任务数 | 0 |
| 工具调用总数 | 0 |
| 委派总数 | 0 |
| 预算耗尽任务数 | 0 |
| 平均引用数 | 8.00 |
| 平均步骤数 | 5.75 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| jv-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 29 | 26.50 | 12455 | passed | passed |
| jv-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 36 | 54.70 | 15280 | passed | passed |
| py-hard-003 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 52 | 42.83 | 13692 | passed | passed |
| jv-hard-001 | feature | completed | 1 | 1 | 1 | 1 | 1 | 0 | 0 | 0 | both | 2 | 108 | 70.90 | 34879 | passed | passed |

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `e8995e5f-775b-4b9b-b3b4-421c07f22f2f` |
| `examples/sample-python` | `d8c5be12-d468-45cd-a92c-6a36f1ac3fd4` |

## Agent Run ID

- `jv-bug-001`: `eae877cb-0d66-4070-beca-af8a1a83728a`
- `jv-test-001`: `0bf9a409-a131-4b6b-a36f-7347501da9fc`
- `py-hard-003`: `66cf4d57-15fc-4cfe-9f57-86b74bb6fb10`
- `jv-hard-001`: `ffed26bd-5f5a-49b5-bbd4-19123b7d7342`
