# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-11-03-G0-full-fixed` |
| arm | `G0` |
| agent_mode | `multi` |
| reviewer | `off` |
| spec | `off` |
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
| tokens 总数 | 104362 |
| 平均耗时 (s) | 20.06 |
| 平均人工介入 | 2.00 |
| 平均 diff 行数 | 40.75 |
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
| py-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 26 | 14.28 | 5296 | passed | passed |
| py-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 29 | 16.32 | 4841 | passed | passed |
| py-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 36 | 14.34 | 5539 | passed | passed |
| py-feat-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 28 | 14.52 | 5087 | passed | passed |
| py-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 19 | 14.29 | 5717 | passed | passed |
| py-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 26 | 18.54 | 5308 | passed | passed |
| jv-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 29 | 18.39 | 5980 | passed | passed |
| jv-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 12 | 18.42 | 6506 | passed | passed |
| jv-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 34 | 20.44 | 6314 | passed | passed |
| jv-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 22 | 18.42 | 6733 | passed | passed |
| jv-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 37 | 20.45 | 6969 | passed | passed |
| py-hard-001 | feature | completed | 1 | 1 | 1 | 0 | 1 | 0 | 0 | 0 | tests | 2 | 132 | 42.66 | 14171 | passed | passed |
| py-hard-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 57 | 26.51 | 5959 | passed | passed |
| py-hard-003 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 55 | 16.46 | 6011 | passed | passed |
| jv-hard-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 77 | 24.42 | 7930 | passed | passed |
| jv-hard-002 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 33 | 22.43 | 6001 | passed | passed |

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `e8995e5f-775b-4b9b-b3b4-421c07f22f2f` |
| `examples/sample-python` | `d8c5be12-d468-45cd-a92c-6a36f1ac3fd4` |

## Agent Run ID

- `py-bug-001`: `9a3f07d8-199b-430b-9c23-ff9544f4b18a`
- `py-bug-002`: `29f6b4db-e878-409d-bbfe-ddcd5c3e6119`
- `py-feat-001`: `1f401006-eb59-4406-9d8c-080d9eb5ca26`
- `py-feat-002`: `d80d4458-9c77-4c2c-8abd-7f000b82b56d`
- `py-ref-001`: `4faa688e-1d04-49ed-84d5-5556205dae54`
- `py-test-001`: `206e8cbb-2c40-4045-a03c-195198870e4f`
- `jv-bug-001`: `94b16856-9570-4b6c-9c11-4ac70079e36a`
- `jv-bug-002`: `209b3487-be86-4cf4-a010-afd92713312b`
- `jv-feat-001`: `0f1e6d58-2df0-40c0-8047-abb6a07ecadc`
- `jv-ref-001`: `f5984608-266f-4b74-b266-7ce071611eee`
- `jv-test-001`: `a7d1337d-aa34-428e-9042-40d8065a5ef3`
- `py-hard-001`: `097aa37b-5e87-4aed-85a8-2a5f30fbd256`
- `py-hard-002`: `3e8c5f3e-ba27-4720-b4c2-97b2e95c183b`
- `py-hard-003`: `83f34903-b2f4-4dd4-b691-fc6c98623bcf`
- `jv-hard-001`: `2ae243e8-58bf-487f-abeb-f8f5612683dd`
- `jv-hard-002`: `fd6fbc82-52a4-41af-8677-50b179da6dae`
