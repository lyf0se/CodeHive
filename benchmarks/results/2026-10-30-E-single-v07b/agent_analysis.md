# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-10-30-E-single-v07b` |
| arm | `single` |
| agent_mode | `single` |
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
| 完成数 | 2 |
| 成功率（测试通过 + 已落盘） | 0.1250 |
| 平均返工轮数 | 0.00 |
| tokens 总数 | 20510 |
| 平均耗时 (s) | 13.78 |
| 平均人工介入 | 0.12 |
| 平均 diff 行数 | 39.88 |
| 落盘后测试通过率 | 0.1250 |
| Reviewer 驳回次数 | 0 |
| 测试失败次数 | 0 |
| Reviewer 振荡任务数 | 0 |
| 工具调用总数 | 0 |
| 委派总数 | 0 |
| 预算耗尽任务数 | 0 |
| 平均引用数 | 1.00 |
| 平均步骤数 | 3.00 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-bug-001 | bugfix | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 0 | 30 | 12.08 | 641 | patch_failed | - |
| py-bug-002 | bugfix | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 0 | 16 | 8.12 | 541 | patch_failed | - |
| py-feat-001 | feature | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 0 | 17 | 10.17 | 506 | patch_failed | - |
| py-feat-002 | feature | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 0 | 39 | 12.17 | 669 | patch_failed | - |
| py-ref-001 | refactor | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 0 | 31 | 12.13 | 672 | patch_failed | - |
| py-test-001 | test | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 0 | 8 | 8.06 | 437 | patch_failed | - |
| jv-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 34 | 18.25 | 4140 | passed | passed |
| jv-bug-002 | bugfix | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 0 | 12 | 8.10 | 479 | patch_failed | - |
| jv-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 14 | 14.11 | 5636 | passed | passed |
| jv-ref-001 | refactor | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 0 | 25 | 10.09 | 572 | patch_failed | - |
| jv-test-001 | test | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 0 | 44 | 12.19 | 753 | patch_failed | - |
| py-hard-001 | feature | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 0 | 82 | 20.29 | 1135 | patch_failed | - |
| py-hard-002 | feature | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 0 | 84 | 18.20 | 1092 | patch_failed | - |
| py-hard-003 | feature | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 0 | 51 | 16.17 | 897 | patch_failed | - |
| jv-hard-001 | feature | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 0 | 53 | 16.14 | 890 | patch_failed | - |
| jv-hard-002 | refactor | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 0 | 98 | 24.22 | 1450 | patch_failed | - |

## 失败记录

- `py-bug-001`: tests_failed_single
- `py-bug-002`: tests_failed_single
- `py-feat-001`: tests_failed_single
- `py-feat-002`: tests_failed_single
- `py-ref-001`: tests_failed_single
- `py-test-001`: tests_failed_single
- `jv-bug-002`: tests_failed_single
- `jv-ref-001`: tests_failed_single
- `jv-test-001`: tests_failed_single
- `py-hard-001`: tests_failed_single
- `py-hard-002`: tests_failed_single
- `py-hard-003`: tests_failed_single
- `jv-hard-001`: tests_failed_single
- `jv-hard-002`: tests_failed_single

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `1832f3e8-08bd-4571-825a-3b06b5171765` |
| `examples/sample-python` | `e1429107-8073-4ff5-ac42-e628efca2483` |

## Agent Run ID

- `py-bug-001`: `09bacdf2-169c-4b17-81a6-a0b5f8000e47`
- `py-bug-002`: `ae3f446d-0be0-488b-860e-99e66f1d0dea`
- `py-feat-001`: `7cc45023-22fb-40e3-9194-c0651e4dba89`
- `py-feat-002`: `9648cdc6-9798-4d6a-8e23-fbe151caa4ab`
- `py-ref-001`: `e79aa9fe-7d5a-4b7d-b97e-ccf47ecd1d44`
- `py-test-001`: `e6922122-8605-4973-a18a-d4ccda3e0427`
- `jv-bug-001`: `7edcec56-c5bd-437c-a16b-e7f10d428c24`
- `jv-bug-002`: `7372b15a-6369-4d54-a74e-77e3ea46dabb`
- `jv-feat-001`: `3deafa3e-028f-48e8-9b03-f19b7bec1266`
- `jv-ref-001`: `3e4100e3-6f47-41ba-a021-25f61d2380f0`
- `jv-test-001`: `bfb7ea40-30b5-4301-81c4-16d86a90ba92`
- `py-hard-001`: `ef53498b-af3a-48a9-870e-345ff0a35595`
- `py-hard-002`: `5ec280a6-12d0-463e-a046-67680f22c701`
- `py-hard-003`: `4b2129b7-3ae0-4f89-8eaf-fbce46bed0ac`
- `jv-hard-001`: `1e9d672d-0bb1-4477-ac3f-c7f8ea2bea29`
- `jv-hard-002`: `2f1a0cb8-88bd-4a72-82c7-b6a6325598b5`
