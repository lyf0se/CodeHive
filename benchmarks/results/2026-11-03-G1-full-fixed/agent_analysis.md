# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-11-03-G1-full-fixed` |
| arm | `G1` |
| agent_mode | `multi` |
| reviewer | `off` |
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
| 平均返工轮数 | 0.06 |
| tokens 总数 | 131609 |
| 平均耗时 (s) | 32.93 |
| 平均人工介入 | 2.00 |
| 平均 diff 行数 | 50.00 |
| 落盘后测试通过率 | 1.0000 |
| Reviewer 驳回次数 | 0 |
| 测试失败次数 | 1 |
| Reviewer 振荡任务数 | 0 |
| 工具调用总数 | 0 |
| 委派总数 | 0 |
| 预算耗尽任务数 | 0 |
| 平均引用数 | 8.00 |
| 平均步骤数 | 4.12 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 27 | 20.41 | 6470 | passed | passed |
| py-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 28 | 20.38 | 5954 | passed | passed |
| py-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 43 | 28.58 | 6951 | passed | passed |
| py-feat-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 45 | 32.48 | 6952 | passed | passed |
| py-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 19 | 22.54 | 6966 | passed | passed |
| py-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 20 | 28.41 | 6813 | passed | passed |
| jv-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 29 | 28.45 | 7446 | passed | passed |
| jv-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 36 | 30.52 | 7279 | passed | passed |
| jv-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 41 | 22.46 | 7412 | passed | passed |
| jv-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 22 | 30.55 | 8375 | passed | passed |
| jv-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 37 | 30.48 | 8497 | passed | passed |
| py-hard-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 120 | 40.71 | 9264 | passed | passed |
| py-hard-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 72 | 36.59 | 7782 | passed | passed |
| py-hard-003 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 52 | 34.58 | 7733 | passed | passed |
| jv-hard-001 | feature | completed | 1 | 1 | 1 | 0 | 1 | 0 | 0 | 0 | tests | 2 | 102 | 62.99 | 17696 | passed | passed |
| jv-hard-002 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 107 | 56.71 | 10019 | passed | passed |

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `e8995e5f-775b-4b9b-b3b4-421c07f22f2f` |
| `examples/sample-python` | `d8c5be12-d468-45cd-a92c-6a36f1ac3fd4` |

## Agent Run ID

- `py-bug-001`: `d7213ec3-1c2f-46be-bb97-0a3dbdb5ade0`
- `py-bug-002`: `12b68506-d6e1-426c-8ebc-a3f30070378d`
- `py-feat-001`: `36acb6ca-16d4-46fa-a2a5-df4c6385423d`
- `py-feat-002`: `5a700b05-983c-45ad-9737-ac9b138c0d10`
- `py-ref-001`: `a464b50a-9831-4cfc-ba5b-e5937b8c88fd`
- `py-test-001`: `32d155c5-046c-4383-bb0d-c5797be48c2d`
- `jv-bug-001`: `b606dfd0-aeb6-4f84-90da-ab5e7570042c`
- `jv-bug-002`: `5b8d4fa5-e2c0-478c-a61f-5ec5afd1235d`
- `jv-feat-001`: `2e5030b1-665a-44b7-b80e-f8d9af07b955`
- `jv-ref-001`: `a81c815d-c4ec-4c59-95ea-b2e9b036647e`
- `jv-test-001`: `cea9fba9-16ad-4bf5-b0c0-38dc64cba581`
- `py-hard-001`: `b614d8d9-028f-44d8-b7a6-dce7f93f4eff`
- `py-hard-002`: `1ee97d6b-0452-43ce-8c7b-5f9a5982c527`
- `py-hard-003`: `36992612-49d7-4493-ab54-7983e10d0754`
- `jv-hard-001`: `ddb42a9f-e566-4be9-becf-6ac7fbb8696d`
- `jv-hard-002`: `2a823bb8-c137-4f20-861e-3e11b425e83b`
