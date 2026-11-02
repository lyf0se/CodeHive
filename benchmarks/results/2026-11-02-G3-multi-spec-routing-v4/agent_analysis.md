# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-11-02-G3-multi-spec-routing-v4` |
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
| 完成数 | 13 |
| 成功率（测试通过 + 已落盘） | 0.8125 |
| 平均返工轮数 | 0.88 |
| tokens 总数 | 377165 |
| 平均耗时 (s) | 45.26 |
| 平均人工介入 | 1.81 |
| 平均 diff 行数 | 47.50 |
| 落盘后测试通过率 | 0.8125 |
| Reviewer 驳回次数 | 13 |
| 测试失败次数 | 9 |
| Reviewer 振荡任务数 | 4 |
| 工具调用总数 | 0 |
| 委派总数 | 0 |
| 预算耗尽任务数 | 0 |
| 平均引用数 | 8.00 |
| 平均步骤数 | 7.62 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 28 | 32.63 | 11179 | passed | passed |
| py-bug-002 | bugfix | completed | 1 | 1 | 1 | 1 | 0 | 0 | 0 | 0 | reviewer | 2 | 33 | 40.77 | 20825 | passed | passed |
| py-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 43 | 32.55 | 12142 | passed | passed |
| py-feat-002 | feature | failed | 0 | 0 | 2 | 2 | 2 | 0 | 0 | 0 | both+reviewer+tests | 1 | 57 | 60.88 | 34986 | patch_failed | - |
| py-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 20 | 28.66 | 11320 | passed | passed |
| py-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 32 | 26.65 | 10936 | passed | passed |
| jv-bug-001 | bugfix | completed | 1 | 1 | 2 | 1 | 2 | 0 | 0 | 0 | both+tests | 2 | 29 | 48.82 | 34702 | passed | passed |
| jv-bug-002 | bugfix | completed | 1 | 1 | 1 | 1 | 0 | 0 | 0 | 0 | reviewer | 2 | 35 | 48.88 | 27810 | passed | passed |
| jv-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 44 | 34.62 | 13234 | passed | passed |
| jv-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 27 | 30.58 | 13674 | passed | passed |
| jv-test-001 | test | completed | 1 | 1 | 1 | 1 | 1 | 0 | 0 | 0 | both | 2 | 32 | 44.72 | 26859 | passed | passed |
| py-hard-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 114 | 34.67 | 14822 | passed | passed |
| py-hard-002 | feature | completed | 1 | 1 | 2 | 1 | 1 | 0 | 0 | 0 | reviewer+tests | 2 | 67 | 62.92 | 39227 | passed | passed |
| py-hard-003 | feature | failed | 0 | 0 | 2 | 2 | 3 | 0 | 0 | 0 | both+tests | 1 | 69 | 69.02 | 33709 | patch_failed | - |
| jv-hard-001 | feature | completed | 1 | 1 | 1 | 1 | 0 | 0 | 0 | 0 | reviewer | 2 | 94 | 60.98 | 29346 | passed | passed |
| jv-hard-002 | refactor | failed | 0 | 0 | 2 | 3 | 0 | 0 | 0 | 0 | reviewer | 1 | 36 | 66.83 | 42394 | passed | - |

## 失败记录

- `py-feat-002`: review_or_tests_not_passed
- `py-hard-003`: review_or_tests_not_passed
- `jv-hard-002`: review_or_tests_not_passed

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `8ac51bb1-5594-4e47-84b2-c061400abd7f` |
| `examples/sample-python` | `63cd56e5-9a7f-4b3a-9c04-f2d15f9ec2d7` |

## Agent Run ID

- `py-bug-001`: `d41e86ba-c2ee-4808-b6d2-c300d84f5c62`
- `py-bug-002`: `a86ca908-d5b8-4c36-9603-1e708c24710f`
- `py-feat-001`: `db68102f-6fed-48fe-ab35-ba6b58183834`
- `py-feat-002`: `7088942e-d675-4fe4-a80c-d9d442c322d3`
- `py-ref-001`: `6e02e257-7a2b-4e59-848b-f62e35e67537`
- `py-test-001`: `4adfdf7f-0f9c-4787-8592-3c858f7472ac`
- `jv-bug-001`: `3fdd090e-f179-420f-a2a1-d71dd861d389`
- `jv-bug-002`: `45181437-291f-48e9-9953-34cac157ddd5`
- `jv-feat-001`: `2b03b619-dd26-4f96-bf04-d920f99b40bb`
- `jv-ref-001`: `4436aab5-6896-46dd-8a9d-2db4da4f2401`
- `jv-test-001`: `22aabe66-da08-48f5-9069-b05788100e4e`
- `py-hard-001`: `e5e04502-f302-4045-a83f-6b9164f8ee36`
- `py-hard-002`: `1e25b5ae-8c94-44f6-87b3-eb5944b1887a`
- `py-hard-003`: `a803fc9b-ce21-44d8-be26-1c33ba39ce1b`
- `jv-hard-001`: `3f5e7922-8887-4d64-9e5c-8ea86026f01d`
- `jv-hard-002`: `f6fd2409-0ec0-490e-b77f-d01707180b11`
