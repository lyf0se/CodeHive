# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-10-30-E-supervisor-v06` |
| arm | `supervisor` |
| agent_mode | `supervisor` |
| reviewer | `n/a` |
| approve | `auto` |
| workspace | `examples/sample-java+examples/sample-python` |
| tasks | `agent_tasks.json` (v0.4) |
| 对话模型 | `qwen/qwen3.7-plus` |
| 向量模型 | `qwen/qwen3.7-text-embedding` |
| prompt_version | `orchestrator-inline-v0.1` |

## 汇总

| 指标 | 值 |
|---|---:|
| 任务数 | 16 |
| 完成数 | 7 |
| 成功率（测试通过 + 已落盘） | 0.4375 |
| 平均返工轮数 | 0.00 |
| tokens 总数 | 245988 |
| 平均耗时 (s) | 81.82 |
| 平均人工介入 | 0.44 |
| 平均 diff 行数 | 21.56 |
| 落盘后测试通过率 | 0.4375 |
| Reviewer 驳回次数 | 0 |
| 测试失败次数 | 0 |
| Reviewer 振荡任务数 | 0 |
| 工具调用总数 | 93 |
| 委派总数 | 21 |
| 预算耗尽任务数 | 4 |
| 平均引用数 | 7.19 |
| 平均步骤数 | 11.50 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-bug-001 | bugfix | failed | 0 | 0 | 0 | 0 | 0 | 3 | 0 | 0 | - | 0 | 0 | 38.37 | 5334 | - | - |
| py-bug-002 | bugfix | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 0 | 0 | 6.10 | 0 | - | - |
| py-feat-001 | feature | failed | 0 | 0 | 0 | 0 | 0 | 1 | 0 | 0 | - | 0 | 0 | 131.19 | 1239 | - | - |
| py-feat-002 | feature | failed | 0 | 0 | 0 | 0 | 0 | 1 | 0 | 0 | - | 0 | 0 | 14.18 | 1244 | - | - |
| py-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 4 | 1 | 0 | - | 1 | 16 | 165.59 | 9119 | passed | passed |
| py-test-001 | test | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 0 | 0 | 120.93 | 0 | - | - |
| jv-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 6 | 1 | 0 | - | 1 | 30 | 42.49 | 14599 | passed | passed |
| jv-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 6 | 1 | 0 | - | 1 | 12 | 42.44 | 14409 | passed | passed |
| jv-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 6 | 1 | 0 | - | 1 | 14 | 44.45 | 14587 | passed | passed |
| jv-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 6 | 1 | 0 | - | 1 | 26 | 56.64 | 15726 | passed | passed |
| jv-test-001 | test | failed | 0 | 0 | 0 | 0 | 0 | 12 | 4 | 1 | - | 0 | 0 | 133.29 | 34949 | - | - |
| py-hard-001 | feature | failed | 0 | 0 | 0 | 0 | 0 | 12 | 3 | 1 | - | 0 | 0 | 167.79 | 38474 | - | - |
| py-hard-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 6 | 1 | 0 | - | 1 | 52 | 56.73 | 14683 | passed | passed |
| py-hard-003 | feature | completed | 1 | 1 | 0 | 0 | 0 | 6 | 1 | 0 | - | 1 | 45 | 46.57 | 14461 | passed | passed |
| jv-hard-001 | feature | failed | 0 | 0 | 0 | 0 | 0 | 12 | 3 | 1 | - | 0 | 75 | 125.26 | 33756 | failed | - |
| jv-hard-002 | refactor | failed | 0 | 0 | 0 | 0 | 0 | 12 | 4 | 1 | - | 0 | 75 | 117.16 | 33408 | failed | - |

## 失败记录

- `py-bug-001`: LLM request failed: Server disconnected without sending a response.
- `py-bug-002`: LLM request failed: 
- `py-feat-001`: LLM request failed: 
- `py-feat-002`: LLM request failed: 
- `py-test-001`: LLM request failed: 
- `jv-test-001`: no_patch
- `py-hard-001`: no_patch
- `jv-hard-001`: tests_failed_supervisor
- `jv-hard-002`: tests_failed_supervisor

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `1832f3e8-08bd-4571-825a-3b06b5171765` |
| `examples/sample-python` | `e1429107-8073-4ff5-ac42-e628efca2483` |

## Agent Run ID

- `py-bug-001`: `3b975b19-f7d4-46fc-a0ec-8a411433b53d`
- `py-bug-002`: `481636a3-d491-4ad2-b686-2db8ae6ac29c`
- `py-feat-001`: `61d29f12-d7bb-439e-819c-c4bddebfd52c`
- `py-feat-002`: `bab41e87-da91-41a7-a27d-abbfa3bff95e`
- `py-ref-001`: `ef9cc8ed-45fd-4cbc-a36c-43336967c90a`
- `py-test-001`: `333f1543-b82c-4f79-aa48-eceee643a764`
- `jv-bug-001`: `e72ca216-fc80-45e5-861a-3f8f2ec3f5b2`
- `jv-bug-002`: `1e40fa85-1f2b-4ea8-be6e-3bd109954c3f`
- `jv-feat-001`: `e7aa219a-1a27-42a0-990d-d420e2bb9d8b`
- `jv-ref-001`: `c0e9c587-0124-4699-a48c-5e2d420ef389`
- `jv-test-001`: `a65a48f6-6e96-4372-a260-66a34ba6306c`
- `py-hard-001`: `7428a817-d35a-4d03-aee0-4e8ea147a50d`
- `py-hard-002`: `01203520-bafc-41af-bb06-fccbb6855e92`
- `py-hard-003`: `8e81ceaa-48bf-4bc5-a917-a607fb0559e8`
- `jv-hard-001`: `cd78cdf6-b8b2-48d1-bc86-c204372b8a27`
- `jv-hard-002`: `22413749-6f98-4dce-bcee-41a22401e8a4`
