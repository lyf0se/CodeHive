# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-11-03-G2-fix4-targeted` |
| arm | `G2-fix4` |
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
| 完成数 | 2 |
| 成功率（测试通过 + 已落盘） | 0.5000 |
| 平均返工轮数 | 1.50 |
| tokens 总数 | 109887 |
| 平均耗时 (s) | 90.70 |
| 平均人工介入 | 1.50 |
| 平均 diff 行数 | 68.25 |
| 落盘后测试通过率 | 0.5000 |
| Reviewer 驳回次数 | 5 |
| 测试失败次数 | 7 |
| Reviewer 振荡任务数 | 3 |
| 工具调用总数 | 0 |
| 委派总数 | 0 |
| 预算耗尽任务数 | 0 |
| 平均引用数 | 8.00 |
| 平均步骤数 | 9.50 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| jv-bug-001 | bugfix | completed | 1 | 1 | 2 | 1 | 1 | 0 | 0 | 0 | reviewer+tests | 2 | 29 | 68.99 | 32393 | passed | passed |
| jv-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 46 | 34.75 | 12932 | passed | passed |
| py-hard-003 | feature | failed | 0 | 0 | 2 | 2 | 3 | 0 | 0 | 0 | both+tests | 1 | 92 | 85.13 | 35869 | patch_failed | - |
| jv-hard-001 | feature | failed | 0 | 0 | 2 | 2 | 3 | 0 | 0 | 0 | both+tests | 1 | 106 | 173.95 | 28693 | patch_failed | - |

## 失败记录

- `py-hard-003`: review_or_tests_not_passed
- `jv-hard-001`: review_or_tests_not_passed

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `e8995e5f-775b-4b9b-b3b4-421c07f22f2f` |
| `examples/sample-python` | `d8c5be12-d468-45cd-a92c-6a36f1ac3fd4` |

## Agent Run ID

- `jv-bug-001`: `52cf7e6f-eed2-44d3-bf0c-dcc0bc75d7a5`
- `jv-test-001`: `3a9c4580-6192-4e82-92ec-26d5361d36b4`
- `py-hard-003`: `242fb20d-d87c-4c7c-a56f-4f870a388986`
- `jv-hard-001`: `0c9acd26-b111-46a2-9a15-fe79a9a8160e`
