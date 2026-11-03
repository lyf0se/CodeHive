# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-11-03-G1-spark-full-fixed2` |
| arm | `G1` |
| agent_mode | `multi` |
| reviewer | `off` |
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
| 完成数 | 15 |
| 成功率（测试通过 + 已落盘） | 0.9375 |
| 平均返工轮数 | 0.56 |
| tokens 总数 | 234537 |
| 平均耗时 (s) | 92.54 |
| 平均人工介入 | 1.94 |
| 平均 diff 行数 | 69.50 |
| 落盘后测试通过率 | 0.9375 |
| Reviewer 驳回次数 | 0 |
| 测试失败次数 | 10 |
| Reviewer 振荡任务数 | 0 |
| 工具调用总数 | 0 |
| 委派总数 | 0 |
| 预算耗尽任务数 | 0 |
| 平均引用数 | 8.00 |
| 平均步骤数 | 5.12 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-bug-001 | bugfix | completed | 1 | 1 | 1 | 0 | 1 | 0 | 0 | 0 | tests | 2 | 39 | 91.21 | 15228 | passed | passed |
| py-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 33 | 50.84 | 8347 | passed | passed |
| py-feat-001 | feature | completed | 1 | 1 | 1 | 0 | 1 | 0 | 0 | 0 | tests | 2 | 69 | 87.14 | 17349 | passed | passed |
| py-feat-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 49 | 56.88 | 8706 | passed | passed |
| py-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 17 | 54.66 | 10055 | passed | passed |
| py-test-001 | test | completed | 1 | 1 | 1 | 0 | 1 | 0 | 0 | 0 | tests | 2 | 25 | 72.96 | 15473 | passed | passed |
| jv-bug-001 | bugfix | completed | 1 | 1 | 1 | 0 | 1 | 0 | 0 | 0 | tests | 2 | 80 | 109.20 | 16454 | passed | passed |
| jv-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 36 | 76.84 | 10349 | passed | passed |
| jv-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 42 | 60.75 | 10445 | passed | passed |
| jv-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 25 | 71.06 | 12360 | passed | passed |
| jv-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 33 | 56.86 | 9773 | passed | passed |
| py-hard-001 | feature | failed | 0 | 0 | 2 | 0 | 3 | 0 | 0 | 0 | tests | 1 | 150 | 206.47 | 26591 | patch_failed | - |
| py-hard-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 72 | 67.04 | 10088 | passed | passed |
| py-hard-003 | feature | completed | 1 | 1 | 1 | 0 | 1 | 0 | 0 | 0 | tests | 2 | 96 | 103.24 | 17952 | passed | passed |
| jv-hard-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 185 | 117.35 | 13458 | passed | passed |
| jv-hard-002 | refactor | completed | 1 | 1 | 2 | 0 | 2 | 0 | 0 | 0 | tests | 2 | 161 | 198.16 | 31909 | passed | passed |

## 失败记录

- `py-hard-001`: review_or_tests_not_passed

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `3cf4176e-a1b3-40a2-bb33-279dbdac3b28` |
| `examples/sample-python` | `10f87293-29e9-4bae-a8a0-065d56979d6f` |

## Agent Run ID

- `py-bug-001`: `158d9fe4-95f8-45df-b04d-eb5bfac916fe`
- `py-bug-002`: `af265d3a-4f53-4044-bfa5-03a71aa05aab`
- `py-feat-001`: `cb6a95bf-12bb-43ef-a3d8-a71b38715de1`
- `py-feat-002`: `428be251-5b86-4237-830c-ef913a16a0f6`
- `py-ref-001`: `f7b03958-d729-4586-a254-3ca3bdf49fbe`
- `py-test-001`: `108f8d46-b6b7-41c6-81aa-086a2380a70c`
- `jv-bug-001`: `6d20fc5f-66c1-4120-9e34-f43ae74b6c90`
- `jv-bug-002`: `1a1e9737-7822-472d-9db1-bb356ea53386`
- `jv-feat-001`: `feb955a0-e2bc-4fc2-b90d-2022660eb931`
- `jv-ref-001`: `315b4cf4-3eda-44d0-acca-5988881746fc`
- `jv-test-001`: `d1ebe4ec-4d8f-4264-9f76-0cab33d19d8e`
- `py-hard-001`: `b9f369f5-0313-4d35-a4dc-9d0182c026fb`
- `py-hard-002`: `2f5c2f08-769f-471f-8059-9ed4c8bea07b`
- `py-hard-003`: `f0c99efa-4803-45b6-9c61-367d89ee2aa8`
- `jv-hard-001`: `c67e30ad-2978-4568-85c6-e95607afb3b0`
- `jv-hard-002`: `ccb58fdf-78da-49b6-9f9e-847135c4c985`
