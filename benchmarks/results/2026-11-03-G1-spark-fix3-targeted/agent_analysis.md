# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-11-03-G1-spark-fix3-targeted` |
| arm | `G1` |
| agent_mode | `multi` |
| reviewer | `off` |
| spec | `on` |
| approve | `auto` |
| workspace | `examples/sample-java+examples/sample-python` |
| tasks | `agent_tasks_spark_fix.json` (0.1-spark-fix) |
| 对话模型 | `xfyun/spark-x2.6` |
| 角色模型 | `{}` |
| 向量模型 | `qwen-dashscope/text-embedding-v4` |
| prompt_version | `orchestrator-inline-v0.1` |

## 汇总

| 指标 | 值 |
|---|---:|
| 任务数 | 3 |
| 完成数 | 2 |
| 成功率（测试通过 + 已落盘） | 0.6667 |
| 平均返工轮数 | 1.00 |
| tokens 总数 | 83394 |
| 平均耗时 (s) | 161.97 |
| 平均人工介入 | 1.67 |
| 平均 diff 行数 | 93.00 |
| 落盘后测试通过率 | 0.6667 |
| Reviewer 驳回次数 | 0 |
| 测试失败次数 | 4 |
| Reviewer 振荡任务数 | 0 |
| 工具调用总数 | 0 |
| 委派总数 | 0 |
| 预算耗尽任务数 | 0 |
| 平均引用数 | 8.00 |
| 平均步骤数 | 6.00 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-ref-001 | refactor | completed | 1 | 1 | 1 | 0 | 1 | 0 | 0 | 0 | tests | 2 | 35 | 247.02 | 47124 | passed | passed |
| py-hard-001 | feature | failed | 0 | 0 | 2 | 0 | 3 | 0 | 0 | 0 | tests | 1 | 147 | 162.05 | 25043 | failed | - |
| jv-hard-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 97 | 76.85 | 11227 | passed | passed |

## 失败记录

- `py-hard-001`: review_or_tests_not_passed

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `3cf4176e-a1b3-40a2-bb33-279dbdac3b28` |
| `examples/sample-python` | `10f87293-29e9-4bae-a8a0-065d56979d6f` |

## Agent Run ID

- `py-ref-001`: `e06b42e5-3e1c-4932-9d64-832d640c1d55`
- `py-hard-001`: `b272f866-69b5-4dc5-9e14-ec4c35ddb98f`
- `jv-hard-001`: `df7cd2f2-5d14-401b-9670-86ab6540e270`
