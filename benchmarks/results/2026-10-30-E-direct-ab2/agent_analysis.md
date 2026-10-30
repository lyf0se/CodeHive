# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-10-30-E-direct-ab2` |
| arm | `direct` |
| agent_mode | `direct` |
| reviewer | `n/a` |
| approve | `auto` |
| workspace | `examples/sample-java+examples/sample-python` |
| tasks | `agent_tasks.json` (v0.4) |
| 对话模型 | `qwen/qwen3.8-flash` |
| 向量模型 | `qwen-dashscope/text-embedding-v4` |
| prompt_version | `orchestrator-inline-v0.1` |

## 汇总

| 指标 | 值 |
|---|---:|
| 任务数 | 16 |
| 完成数 | 8 |
| 成功率（测试通过 + 已落盘） | 0.5000 |
| 平均返工轮数 | 0.00 |
| tokens 总数 | 43413 |
| 平均耗时 (s) | 9.61 |
| 平均人工介入 | 0.50 |
| 平均 diff 行数 | 42.56 |
| 落盘后测试通过率 | 0.5000 |
| Reviewer 驳回次数 | 0 |
| 测试失败次数 | 0 |
| Reviewer 振荡任务数 | 0 |
| 工具调用总数 | 0 |
| 委派总数 | 0 |
| 预算耗尽任务数 | 0 |
| 平均引用数 | 9.62 |
| 平均步骤数 | 3.00 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 29 | 8.13 | 2629 | passed | passed |
| py-bug-002 | bugfix | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 0 | 39 | 8.08 | 2728 | patch_failed | - |
| py-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 13 | 8.10 | 2496 | passed | passed |
| py-feat-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 29 | 10.11 | 2685 | passed | passed |
| py-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 17 | 8.11 | 2604 | passed | passed |
| py-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 25 | 10.11 | 2687 | passed | passed |
| jv-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 30 | 14.15 | 2446 | passed | passed |
| jv-bug-002 | bugfix | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 0 | 12 | 4.07 | 2325 | patch_failed | - |
| jv-feat-001 | feature | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 0 | 21 | 6.06 | 2337 | patch_failed | - |
| jv-ref-001 | refactor | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 0 | 18 | 6.07 | 2363 | patch_failed | - |
| jv-test-001 | test | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 0 | 49 | 8.06 | 2699 | patch_failed | - |
| py-hard-001 | feature | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 0 | 109 | 14.10 | 3487 | patch_failed | - |
| py-hard-002 | feature | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 0 | 78 | 10.12 | 3119 | patch_failed | - |
| py-hard-003 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 29 | 8.10 | 2652 | passed | passed |
| jv-hard-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 46 | 14.24 | 2613 | passed | passed |
| jv-hard-002 | refactor | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 0 | 137 | 16.17 | 3543 | patch_failed | - |

## 失败记录

- `py-bug-002`: tests_failed_single
- `jv-bug-002`: tests_failed_single
- `jv-feat-001`: tests_failed_single
- `jv-ref-001`: tests_failed_single
- `jv-test-001`: tests_failed_single
- `py-hard-001`: tests_failed_single
- `py-hard-002`: tests_failed_single
- `jv-hard-002`: tests_failed_single

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `8ac51bb1-5594-4e47-84b2-c061400abd7f` |
| `examples/sample-python` | `c2a0030f-2d48-46c9-a97b-a86f9521718c` |

## Agent Run ID

- `py-bug-001`: `c0cd240f-09e4-43f7-9d74-e8c6aceaeb6c`
- `py-bug-002`: `26c37912-1501-4aa2-b718-74f5088e1557`
- `py-feat-001`: `ae43d091-12ef-4ff7-bf0b-d94a62f34fcc`
- `py-feat-002`: `3193da03-5cef-41bb-92c5-066c8d45aba9`
- `py-ref-001`: `88888109-0f00-4485-bd3d-1b037d41d27c`
- `py-test-001`: `89892d50-8b4c-4e60-9d30-3d8a6166c44e`
- `jv-bug-001`: `e24cc06c-8a7a-4a96-8ffd-4a94079d3704`
- `jv-bug-002`: `e5495692-673a-4b85-a980-07c504941c6b`
- `jv-feat-001`: `e6da120f-1670-40c3-a144-c72686f0d5a3`
- `jv-ref-001`: `d2cf2091-523b-4914-ad9a-6047a61fe45b`
- `jv-test-001`: `132e23b5-216d-4c6d-b5af-def9830f4069`
- `py-hard-001`: `614fa110-713d-4150-8e12-f33da6ee27e3`
- `py-hard-002`: `2b6aa088-0824-4aee-a0da-dd8bb6a2bb9a`
- `py-hard-003`: `eea73bdd-31fd-40cf-89cf-7202cde4cd8e`
- `jv-hard-001`: `d37af8a0-634d-45d4-ac5c-54d08f55673b`
- `jv-hard-002`: `dd9edbe8-9aa8-49c2-b0c9-55ca396323af`
