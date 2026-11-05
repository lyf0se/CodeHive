# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-11-03-G2-full-fixed` |
| arm | `G2` |
| agent_mode | `multi` |
| reviewer | `on` |
| spec | `on` |
| approve | `auto` |
| workspace | `examples/sample-java+examples/sample-python` |
| tasks | `agent_tasks.json` (v0.4) |
| 对话模型 | `qwen/qwen3.8-flash` |
| 角色模型 | `{}` |
| 向量模型 | `qwen-dashscope/text-embedding-v4` |
| prompt_version | `orchestrator-inline-v0.1` |

## 汇总

| 指标 | 值 |
|---|---:|
| 任务数 | 16 |
| 完成数 | 16 |
| 成功率（测试通过 + 已落盘） | 1.0000 |
| 平均返工轮数 | 0.12 |
| tokens 总数 | 244943 |
| 平均耗时 (s) | 36.87 |
| 平均人工介入 | 2.00 |
| 平均 diff 行数 | 48.19 |
| 落盘后测试通过率 | 1.0000 |
| Reviewer 驳回次数 | 2 |
| 测试失败次数 | 0 |
| Reviewer 振荡任务数 | 1 |
| 工具调用总数 | 0 |
| 委派总数 | 0 |
| 预算耗尽任务数 | 0 |
| 平均引用数 | 8.00 |
| 平均步骤数 | 5.38 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-bug-001 | bugfix | completed | 1 | 1 | 1 | 1 | 0 | 0 | 0 | 0 | reviewer | 2 | 66 | 36.61 | 22558 | passed | passed |
| py-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 31 | 30.58 | 11090 | passed | passed |
| py-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 44 | 32.54 | 12109 | passed | passed |
| py-feat-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 42 | 32.61 | 12458 | passed | passed |
| py-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 20 | 26.49 | 12031 | passed | passed |
| py-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 19 | 24.50 | 11270 | passed | passed |
| jv-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 29 | 30.60 | 12884 | passed | passed |
| jv-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 36 | 42.80 | 15138 | passed | passed |
| jv-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 41 | 30.57 | 13166 | passed | passed |
| jv-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 22 | 28.57 | 14615 | passed | passed |
| jv-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 38 | 34.48 | 15563 | passed | passed |
| py-hard-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 117 | 40.62 | 15919 | passed | passed |
| py-hard-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 64 | 38.59 | 13625 | passed | passed |
| py-hard-003 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 55 | 52.85 | 14270 | passed | passed |
| jv-hard-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 111 | 46.76 | 18073 | passed | passed |
| jv-hard-002 | refactor | completed | 1 | 1 | 1 | 1 | 0 | 0 | 0 | 0 | reviewer | 2 | 36 | 60.75 | 30174 | passed | passed |

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `e8995e5f-775b-4b9b-b3b4-421c07f22f2f` |
| `examples/sample-python` | `d8c5be12-d468-45cd-a92c-6a36f1ac3fd4` |

## Agent Run ID

- `py-bug-001`: `e692ee96-b9dd-47b5-8cdd-15b1ed00438a`
- `py-bug-002`: `2ef8097a-4624-43ae-a371-04877ebe8a06`
- `py-feat-001`: `84c045aa-5b29-44d5-bb3c-e63a30ba5981`
- `py-feat-002`: `418a1b7a-8ab7-45c1-bca9-3cec2e9368f0`
- `py-ref-001`: `09fd0703-1729-4696-b386-b9b90a9b506c`
- `py-test-001`: `d9fbbfd9-946e-4b4f-be11-13bc0ccb3bba`
- `jv-bug-001`: `8489e3b7-4781-45ee-8ef7-12254e712897`
- `jv-bug-002`: `a3e6c739-fd06-48af-bbd9-baed161b2e97`
- `jv-feat-001`: `ed6fa951-eb6c-45d1-bbb0-f3a189b31212`
- `jv-ref-001`: `7148b009-4987-47bc-beb9-de7701b696e2`
- `jv-test-001`: `d8b5d02d-b0d4-47b7-912b-68d0a3e021dc`
- `py-hard-001`: `8f4ce194-3548-4dbf-8efa-950d1fef455a`
- `py-hard-002`: `9cdb4a10-8b0e-4185-91c7-9bd1e35105ef`
- `py-hard-003`: `3a550eb5-e389-43d3-93a9-0fcc95ca51a2`
- `jv-hard-001`: `1ede658c-e743-4e56-94c0-4b0efb5aca18`
- `jv-hard-002`: `e94228d3-748f-4e92-b821-d83e3a8d47d0`
