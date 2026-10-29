# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-10-30-E-supervisor-v06b` |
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
| 完成数 | 13 |
| 成功率（测试通过 + 已落盘） | 0.8125 |
| 平均返工轮数 | 0.00 |
| tokens 总数 | 309812 |
| 平均耗时 (s) | 66.37 |
| 平均人工介入 | 0.81 |
| 平均 diff 行数 | 22.69 |
| 落盘后测试通过率 | 0.8125 |
| Reviewer 驳回次数 | 0 |
| 测试失败次数 | 0 |
| Reviewer 振荡任务数 | 0 |
| 工具调用总数 | 116 |
| 委派总数 | 21 |
| 预算耗尽任务数 | 2 |
| 平均引用数 | 8.00 |
| 平均步骤数 | 14.50 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 6 | 1 | 0 | - | 1 | 30 | 40.37 | 15320 | passed | passed |
| py-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 6 | 1 | 0 | - | 1 | 28 | 42.37 | 13453 | passed | passed |
| py-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 6 | 1 | 0 | - | 1 | 9 | 38.41 | 14326 | passed | passed |
| py-feat-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 6 | 1 | 0 | - | 1 | 26 | 38.32 | 15021 | passed | passed |
| py-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 7 | 1 | 0 | - | 1 | 16 | 56.46 | 20092 | passed | passed |
| py-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 6 | 1 | 0 | - | 1 | 23 | 44.43 | 14638 | passed | passed |
| jv-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 6 | 1 | 0 | - | 1 | 30 | 54.47 | 14782 | passed | passed |
| jv-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 6 | 1 | 0 | - | 1 | 12 | 46.34 | 14466 | passed | passed |
| jv-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 6 | 1 | 0 | - | 1 | 14 | 40.34 | 14466 | passed | passed |
| jv-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 5 | 1 | 0 | - | 1 | 23 | 42.28 | 12849 | passed | passed |
| jv-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 10 | 2 | 0 | - | 1 | 20 | 108.67 | 27268 | passed | passed |
| py-hard-001 | feature | failed | 0 | 0 | 0 | 0 | 0 | 12 | 2 | 1 | - | 0 | 0 | 134.87 | 36942 | - | - |
| py-hard-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 6 | 1 | 0 | - | 1 | 58 | 50.42 | 14702 | passed | passed |
| py-hard-003 | feature | failed | 0 | 0 | 0 | 0 | 0 | 10 | 3 | 0 | - | 0 | 0 | 136.94 | 27214 | - | - |
| jv-hard-001 | feature | failed | 0 | 0 | 0 | 0 | 0 | 12 | 2 | 1 | - | 0 | 0 | 130.81 | 38907 | - | - |
| jv-hard-002 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 6 | 1 | 0 | - | 1 | 74 | 56.42 | 15366 | passed | passed |

## 失败记录

- `py-hard-001`: no_patch
- `py-hard-003`: no_patch
- `jv-hard-001`: no_patch

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `1832f3e8-08bd-4571-825a-3b06b5171765` |
| `examples/sample-python` | `e1429107-8073-4ff5-ac42-e628efca2483` |

## Agent Run ID

- `py-bug-001`: `96677c02-d551-4b4c-973f-58c25d893647`
- `py-bug-002`: `e3b821bd-59bc-4a86-bcf3-5bf7e6a71287`
- `py-feat-001`: `6082ed1a-a4de-47c6-bd7d-634c2f7b608c`
- `py-feat-002`: `f8e6cd95-99d0-474b-90b6-80b37aca9827`
- `py-ref-001`: `c61aafd3-2b26-4532-882b-90e150817722`
- `py-test-001`: `809c388b-a451-4c82-ad2c-17f5307c9a68`
- `jv-bug-001`: `d4d28f05-53c3-45c6-b7fd-634a284efb7c`
- `jv-bug-002`: `c93f2fe6-b48d-4182-9abe-afc3e7de004b`
- `jv-feat-001`: `40a4a0bc-b000-47df-a229-5b6a67b687e1`
- `jv-ref-001`: `5011b669-c173-47a6-b403-d98e603e4f51`
- `jv-test-001`: `7fc87670-f4bc-4ca2-aa1a-1d8db8adc3a0`
- `py-hard-001`: `cf2cce18-d11d-4753-9000-ba2dff4b5afb`
- `py-hard-002`: `41999cf6-a26f-4968-838d-6679db92d8b7`
- `py-hard-003`: `d0814292-5670-44cb-af85-bf563fa14928`
- `jv-hard-001`: `33bfc189-4b6f-40d8-9b9f-b27234f425c8`
- `jv-hard-002`: `a4f4fbec-9715-402e-8d8b-774f7041265f`
