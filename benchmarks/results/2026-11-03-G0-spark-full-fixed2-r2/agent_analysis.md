# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-11-03-G0-spark-full-fixed2-r2` |
| arm | `G0` |
| agent_mode | `multi` |
| reviewer | `off` |
| spec | `off` |
| approve | `auto` |
| workspace | `examples/sample-java+examples/sample-python` |
| tasks | `agent_tasks.json` (v0.4) |
| 对话模型 | `xfyun/spark-x2.6` |
| 角色模型 | `{}` |
| 向量模型 | `qwen-dashscope/text-embedding-v4` |
| prompt_version | `orchestrator-inline-v0.1` |

## 汇总

| 指标 | 值 |
|---|---:|
| 任务数 | 16 |
| 完成数 | 12 |
| 成功率（测试通过 + 已落盘） | 0.7500 |
| 平均返工轮数 | 0.44 |
| tokens 总数 | 160960 |
| 平均耗时 (s) | 63.60 |
| 平均人工介入 | 1.75 |
| 平均 diff 行数 | 49.81 |
| 落盘后测试通过率 | 0.7500 |
| Reviewer 驳回次数 | 0 |
| 测试失败次数 | 10 |
| Reviewer 振荡任务数 | 0 |
| 工具调用总数 | 0 |
| 委派总数 | 0 |
| 预算耗尽任务数 | 0 |
| 平均引用数 | 7.50 |
| 平均步骤数 | 4.81 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 64 | 56.78 | 7355 | passed | passed |
| py-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 32 | 26.46 | 6072 | passed | passed |
| py-feat-001 | feature | completed | 1 | 1 | 1 | 0 | 1 | 0 | 0 | 0 | tests | 2 | 26 | 65.08 | 14007 | passed | passed |
| py-feat-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 57 | 32.59 | 6966 | passed | passed |
| py-ref-001 | refactor | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 0 | 222.47 | 1805 | - | - |
| py-test-001 | test | failed | 0 | 0 | 2 | 0 | 3 | 0 | 0 | 0 | tests | 1 | 23 | 48.68 | 17510 | failed | - |
| jv-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 36 | 44.74 | 8673 | passed | passed |
| jv-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 15 | 22.49 | 7280 | passed | passed |
| jv-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 43 | 40.69 | 8573 | passed | passed |
| jv-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 25 | 32.67 | 9109 | passed | passed |
| jv-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 37 | 34.53 | 7683 | passed | passed |
| py-hard-001 | feature | failed | 0 | 0 | 2 | 0 | 3 | 0 | 0 | 0 | tests | 1 | 112 | 111.63 | 19955 | failed | - |
| py-hard-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 77 | 59.37 | 8168 | passed | passed |
| py-hard-003 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 51 | 36.77 | 8303 | passed | passed |
| jv-hard-001 | feature | failed | 0 | 0 | 2 | 0 | 3 | 0 | 0 | 0 | tests | 1 | 58 | 123.73 | 20565 | failed | - |
| jv-hard-002 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 141 | 58.96 | 8936 | passed | passed |

## 失败记录

- `py-ref-001`: coder_failed: file_contents produced no changes
- `py-test-001`: review_or_tests_not_passed
- `py-hard-001`: review_or_tests_not_passed
- `jv-hard-001`: review_or_tests_not_passed

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `3cf4176e-a1b3-40a2-bb33-279dbdac3b28` |
| `examples/sample-python` | `10f87293-29e9-4bae-a8a0-065d56979d6f` |

## Agent Run ID

- `py-bug-001`: `5f429601-f1a8-42a1-a6a3-dbaa50457878`
- `py-bug-002`: `c33ed377-caea-48d8-970a-fe9e9e269011`
- `py-feat-001`: `d3eddd05-d103-4c19-a7f5-8be86dec4448`
- `py-feat-002`: `03a99482-f7e2-44b7-9041-031b913246e7`
- `py-ref-001`: `656855b4-40d6-4cf4-b361-1c3afe94dfe7`
- `py-test-001`: `58119345-99c7-4fff-a151-355668f09266`
- `jv-bug-001`: `6ed2ba9f-7b7b-4d57-85b4-9a8470d40498`
- `jv-bug-002`: `93305503-ac46-4b5d-8046-5ed7479f0619`
- `jv-feat-001`: `f84c8e84-73bc-439a-b493-d0358bae9963`
- `jv-ref-001`: `d624c850-729e-4893-a010-cd7b421ba9df`
- `jv-test-001`: `65d7dac5-770b-4f6b-b33e-53b40201c35d`
- `py-hard-001`: `c44813dd-f001-4996-9fce-e8fd0b019c8c`
- `py-hard-002`: `5287cf61-59f5-4036-9b98-b7fc8877452d`
- `py-hard-003`: `e09d1c1f-fe8e-4b91-ac24-b9b419ead6fb`
- `jv-hard-001`: `2d9f496a-3d60-4cf6-9225-68d14be4cbe6`
- `jv-hard-002`: `0426eabe-bdbd-43a5-8bd7-e90df619ba59`
