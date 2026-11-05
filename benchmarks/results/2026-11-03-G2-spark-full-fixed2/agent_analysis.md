# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-11-03-G2-spark-full-fixed2` |
| arm | `G2` |
| agent_mode | `multi` |
| reviewer | `on` |
| spec | `on` |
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
| 完成数 | 14 |
| 成功率（测试通过 + 已落盘） | 0.8750 |
| 平均返工轮数 | 0.50 |
| tokens 总数 | 436888 |
| 平均耗时 (s) | 108.03 |
| 平均人工介入 | 1.88 |
| 平均 diff 行数 | 63.56 |
| 落盘后测试通过率 | 0.8750 |
| Reviewer 驳回次数 | 6 |
| 测试失败次数 | 10 |
| Reviewer 振荡任务数 | 2 |
| 工具调用总数 | 0 |
| 委派总数 | 0 |
| 预算耗尽任务数 | 0 |
| 平均引用数 | 8.00 |
| 平均步骤数 | 6.50 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 65 | 66.75 | 15804 | passed | passed |
| py-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 29 | 87.17 | 13680 | passed | passed |
| py-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 42 | 77.15 | 17720 | passed | passed |
| py-feat-002 | feature | completed | 1 | 1 | 1 | 0 | 1 | 0 | 0 | 0 | tests | 2 | 79 | 129.20 | 33800 | passed | passed |
| py-ref-001 | refactor | completed | 1 | 1 | 1 | 0 | 1 | 0 | 0 | 0 | tests | 2 | 46 | 129.30 | 37483 | passed | passed |
| py-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 21 | 64.71 | 15606 | passed | passed |
| jv-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 34 | 65.22 | 18600 | passed | passed |
| jv-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 35 | 73.18 | 19027 | passed | passed |
| jv-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 43 | 70.18 | 19167 | passed | passed |
| jv-ref-001 | refactor | completed | 1 | 1 | 1 | 1 | 1 | 0 | 0 | 0 | both | 2 | 75 | 166.01 | 47403 | passed | passed |
| jv-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 58 | 76.97 | 18101 | passed | passed |
| py-hard-001 | feature | failed | 0 | 0 | 2 | 2 | 3 | 0 | 0 | 0 | both+tests | 1 | 123 | 210.63 | 51762 | failed | - |
| py-hard-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 93 | 81.14 | 18796 | passed | passed |
| py-hard-003 | feature | failed | 0 | 0 | 2 | 2 | 3 | 0 | 0 | 0 | both+tests | 1 | 62 | 196.09 | 46579 | patch_failed | - |
| jv-hard-001 | feature | completed | 1 | 1 | 1 | 1 | 1 | 0 | 0 | 0 | both | 2 | 109 | 137.62 | 42481 | passed | passed |
| jv-hard-002 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 103 | 97.16 | 20879 | passed | passed |

## 失败记录

- `py-hard-001`: review_or_tests_not_passed
- `py-hard-003`: review_or_tests_not_passed

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `3cf4176e-a1b3-40a2-bb33-279dbdac3b28` |
| `examples/sample-python` | `10f87293-29e9-4bae-a8a0-065d56979d6f` |

## Agent Run ID

- `py-bug-001`: `f35a08e0-4803-4908-891b-b6f0ddd39320`
- `py-bug-002`: `6f677f50-5bfc-4ed4-b39f-ae1fa80d8157`
- `py-feat-001`: `6e85ab3b-2d47-4c0b-b0ec-2e011d5919bf`
- `py-feat-002`: `752f080b-7843-495d-aa96-ec837b5afc4b`
- `py-ref-001`: `7ea50c97-15e5-414b-ae7f-9a1f56363a95`
- `py-test-001`: `3eeb92a1-3e4a-4fa7-8a92-b4c0fba5cceb`
- `jv-bug-001`: `f63b1e51-3a72-46af-8a46-013a8ec3d513`
- `jv-bug-002`: `a1b1d019-ad9c-409c-a090-40204a14de1c`
- `jv-feat-001`: `d06721c6-d7ea-4df6-a752-95bda50646f4`
- `jv-ref-001`: `4c249d89-91cf-4a95-b83a-6a9241065ab0`
- `jv-test-001`: `a95e9ef7-931a-4c00-b15c-771d9360f79d`
- `py-hard-001`: `07f4a0bc-f46d-49f8-b94b-378b7917a6f5`
- `py-hard-002`: `1e5d1f28-9697-4eb3-a134-7c6e5ce32dcf`
- `py-hard-003`: `e4d6fdbb-b94e-4f06-97ac-d6be00e08dcf`
- `jv-hard-001`: `af302ad9-840b-4e81-94c1-2c7f7adb78ba`
- `jv-hard-002`: `7035dfb7-db52-4796-8b55-56c82c3adeb9`
