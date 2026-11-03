# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-11-02-G3-multi-spec-routing-r2` |
| arm | `G3` |
| agent_mode | `multi` |
| reviewer | `on` |
| spec | `on` |
| approve | `auto` |
| workspace | `examples/sample-java+examples/sample-python` |
| tasks | `agent_tasks.json` (v0.4) |
| 对话模型 | `qwen/qwen3.8-flash` |
| 角色模型 | `{"planner": "qwen3.7-plus", "analyzer": "qwen3.8-flash", "coder": "qwen3.8-flash", "reviewer": "qwen3.7-plus"}` |
| 向量模型 | `qwen-dashscope/text-embedding-v4` |
| prompt_version | `orchestrator-inline-v0.1` |

## 汇总

| 指标 | 值 |
|---|---:|
| 任务数 | 16 |
| 完成数 | 12 |
| 成功率（测试通过 + 已落盘） | 0.7500 |
| 平均返工轮数 | 1.06 |
| tokens 总数 | 406162 |
| 平均耗时 (s) | 52.94 |
| 平均人工介入 | 1.75 |
| 平均 diff 行数 | 46.81 |
| 落盘后测试通过率 | 0.7500 |
| Reviewer 驳回次数 | 16 |
| 测试失败次数 | 12 |
| Reviewer 振荡任务数 | 7 |
| 工具调用总数 | 0 |
| 委派总数 | 0 |
| 预算耗尽任务数 | 0 |
| 平均引用数 | 8.00 |
| 平均步骤数 | 8.19 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-bug-001 | bugfix | failed | 0 | 0 | 2 | 2 | 1 | 0 | 0 | 0 | reviewer+tests | 1 | 60 | 69.14 | 35523 | patch_failed | - |
| py-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 26 | 30.65 | 10358 | passed | passed |
| py-feat-001 | feature | completed | 1 | 1 | 1 | 1 | 1 | 0 | 0 | 0 | both | 2 | 53 | 42.63 | 23138 | passed | passed |
| py-feat-002 | feature | completed | 1 | 1 | 2 | 1 | 1 | 0 | 0 | 0 | reviewer+tests | 2 | 60 | 58.87 | 34541 | passed | passed |
| py-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 20 | 26.57 | 11359 | passed | passed |
| py-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 25 | 26.53 | 10769 | passed | passed |
| jv-bug-001 | bugfix | failed | 0 | 0 | 2 | 2 | 2 | 0 | 0 | 0 | both+reviewer+tests | 1 | 74 | 54.78 | 35652 | patch_failed | - |
| jv-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 35 | 34.61 | 13815 | passed | passed |
| jv-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 52 | 38.64 | 13391 | passed | passed |
| jv-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 25 | 32.59 | 13573 | passed | passed |
| jv-test-001 | test | completed | 1 | 1 | 2 | 1 | 2 | 0 | 0 | 0 | both+tests | 2 | 43 | 58.88 | 40297 | passed | passed |
| py-hard-001 | feature | completed | 1 | 1 | 2 | 2 | 0 | 0 | 0 | 0 | reviewer | 2 | 113 | 131.64 | 30599 | passed | passed |
| py-hard-002 | feature | completed | 1 | 1 | 1 | 1 | 1 | 0 | 0 | 0 | both | 2 | 55 | 44.77 | 23859 | passed | passed |
| py-hard-003 | feature | failed | 0 | 0 | 2 | 2 | 3 | 0 | 0 | 0 | both+tests | 1 | 63 | 60.85 | 36859 | patch_failed | - |
| jv-hard-001 | feature | completed | 1 | 1 | 1 | 1 | 1 | 0 | 0 | 0 | both | 2 | 10 | 62.89 | 28361 | passed | passed |
| jv-hard-002 | refactor | failed | 0 | 0 | 2 | 3 | 0 | 0 | 0 | 0 | reviewer | 1 | 35 | 72.95 | 44068 | passed | - |

## 失败记录

- `py-bug-001`: review_or_tests_not_passed
- `jv-bug-001`: review_or_tests_not_passed
- `py-hard-003`: review_or_tests_not_passed
- `jv-hard-002`: review_or_tests_not_passed

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `8ac51bb1-5594-4e47-84b2-c061400abd7f` |
| `examples/sample-python` | `63cd56e5-9a7f-4b3a-9c04-f2d15f9ec2d7` |

## Agent Run ID

- `py-bug-001`: `9c87875b-7345-417f-bd10-31e253b2807d`
- `py-bug-002`: `e4289412-40f1-49e3-8be2-9c7140b8d89b`
- `py-feat-001`: `cd723e53-1ce0-42fd-8e5b-4e03e63253f8`
- `py-feat-002`: `d8f95288-c783-4523-ae55-5c2da448e420`
- `py-ref-001`: `ed9d5b46-d65e-45f5-969e-c0e834e2825e`
- `py-test-001`: `4d70dbe7-729c-4157-8781-1f346cd97376`
- `jv-bug-001`: `57749611-2f59-42e1-9f8c-3cf50137bf8e`
- `jv-bug-002`: `0bafcea3-e8f7-4478-aeb6-5fdafbae1de1`
- `jv-feat-001`: `d97729dd-ca44-4108-b6fd-94e69c1636fe`
- `jv-ref-001`: `0e3f0bc0-ce06-45c6-a8ca-93d77563400b`
- `jv-test-001`: `ce8aa2d1-aed3-4430-88bf-0dfb18d04adb`
- `py-hard-001`: `0ea74297-964e-4f05-a67b-5597939db7bc`
- `py-hard-002`: `7d04651e-feab-4f4e-a340-7657a1255a3e`
- `py-hard-003`: `de469ad7-8d93-4931-971a-76c4f391b121`
- `jv-hard-001`: `28d44aac-299b-4acc-aebb-61db51671438`
- `jv-hard-002`: `ef7746ef-1387-4882-898b-5e7a1b8f6ed8`
