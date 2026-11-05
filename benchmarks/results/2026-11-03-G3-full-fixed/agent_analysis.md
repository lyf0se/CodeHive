# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-11-03-G3-full-fixed` |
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
| 完成数 | 16 |
| 成功率（测试通过 + 已落盘） | 1.0000 |
| 平均返工轮数 | 0.12 |
| tokens 总数 | 247052 |
| 平均耗时 (s) | 41.71 |
| 平均人工介入 | 2.00 |
| 平均 diff 行数 | 48.19 |
| 落盘后测试通过率 | 1.0000 |
| Reviewer 驳回次数 | 2 |
| 测试失败次数 | 0 |
| Reviewer 振荡任务数 | 0 |
| 工具调用总数 | 0 |
| 委派总数 | 0 |
| 预算耗尽任务数 | 0 |
| 平均引用数 | 8.00 |
| 平均步骤数 | 5.38 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 27 | 32.64 | 11655 | passed | passed |
| py-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 26 | 32.59 | 10714 | passed | passed |
| py-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 41 | 38.60 | 13923 | passed | passed |
| py-feat-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 45 | 46.73 | 13023 | passed | passed |
| py-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 19 | 28.61 | 11973 | passed | passed |
| py-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 23 | 32.64 | 11212 | passed | passed |
| jv-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 29 | 30.57 | 13089 | passed | passed |
| jv-bug-002 | bugfix | completed | 1 | 1 | 1 | 1 | 0 | 0 | 0 | 0 | reviewer | 2 | 36 | 48.73 | 27702 | passed | passed |
| jv-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 40 | 36.75 | 13723 | passed | passed |
| jv-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 28 | 30.65 | 14365 | passed | passed |
| jv-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 33 | 36.65 | 15162 | passed | passed |
| py-hard-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 128 | 73.04 | 16921 | passed | passed |
| py-hard-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 60 | 38.69 | 13176 | passed | passed |
| py-hard-003 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 61 | 38.73 | 13702 | passed | passed |
| jv-hard-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 91 | 64.86 | 17303 | passed | passed |
| jv-hard-002 | refactor | completed | 1 | 1 | 1 | 1 | 0 | 0 | 0 | 0 | reviewer | 2 | 84 | 56.81 | 29409 | passed | passed |

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `e8995e5f-775b-4b9b-b3b4-421c07f22f2f` |
| `examples/sample-python` | `d8c5be12-d468-45cd-a92c-6a36f1ac3fd4` |

## Agent Run ID

- `py-bug-001`: `a7592ad2-9a49-4e66-9369-3aaae28f1e94`
- `py-bug-002`: `e5f43ffb-8cb6-42c9-8bca-4c09be9f3c0e`
- `py-feat-001`: `866e52cc-3306-4c44-acdd-d278020ce02f`
- `py-feat-002`: `1f2baab6-d8ce-4e05-9f5a-14cf421d2c94`
- `py-ref-001`: `694faea4-5540-4676-a4b8-24cb90e9b42f`
- `py-test-001`: `bcd0ce7f-601d-4049-837a-c8f6724e2de8`
- `jv-bug-001`: `97684144-bfc8-4f18-adde-f79c4d0aa188`
- `jv-bug-002`: `ebb5a6b7-4fb6-4cf0-ab95-2ca1b00aa41f`
- `jv-feat-001`: `afeef5bd-85f4-440c-98bc-b9a5702464e1`
- `jv-ref-001`: `1ee00100-43b5-4fb7-93d3-a6b2213789be`
- `jv-test-001`: `92585257-446f-4266-a595-ef2b207ee0a5`
- `py-hard-001`: `359d2055-4e26-4246-8901-a44abeb81d58`
- `py-hard-002`: `c01cac1b-e4d5-4c14-910b-2f2f2c5004d4`
- `py-hard-003`: `2743f5c6-61e7-468f-b4dd-76251fb4996e`
- `jv-hard-001`: `6cc2935b-5455-4027-9886-c84c24def0f6`
- `jv-hard-002`: `b648eae4-b50c-46a8-a29d-ed7736690464`
