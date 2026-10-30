# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-10-30-E-single-kb-ab2` |
| arm | `single` |
| agent_mode | `single` |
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
| 完成数 | 12 |
| 成功率（测试通过 + 已落盘） | 0.7500 |
| 平均返工轮数 | 0.00 |
| tokens 总数 | 79598 |
| 平均耗时 (s) | 16.05 |
| 平均人工介入 | 0.75 |
| 平均 diff 行数 | 40.25 |
| 落盘后测试通过率 | 0.7500 |
| Reviewer 驳回次数 | 0 |
| 测试失败次数 | 0 |
| Reviewer 振荡任务数 | 0 |
| 工具调用总数 | 0 |
| 委派总数 | 0 |
| 预算耗尽任务数 | 0 |
| 平均引用数 | 8.00 |
| 平均步骤数 | 3.00 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 28 | 12.25 | 4348 | passed | passed |
| py-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 30 | 16.17 | 4090 | passed | passed |
| py-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 43 | 22.16 | 4748 | passed | passed |
| py-feat-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 29 | 14.20 | 4249 | passed | passed |
| py-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 19 | 14.16 | 4846 | passed | passed |
| py-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 22 | 12.13 | 4398 | passed | passed |
| jv-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 29 | 18.23 | 4845 | passed | passed |
| jv-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 12 | 16.25 | 5179 | passed | passed |
| jv-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 35 | 18.19 | 5129 | passed | passed |
| jv-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 22 | 16.15 | 5592 | passed | passed |
| jv-test-001 | test | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 0 | 39 | 10.08 | 5734 | patch_failed | - |
| py-hard-001 | feature | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 0 | 119 | 20.17 | 6303 | failed | - |
| py-hard-002 | feature | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 0 | 54 | 12.21 | 4792 | patch_failed | - |
| py-hard-003 | feature | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 0 | 58 | 12.09 | 4403 | patch_failed | - |
| jv-hard-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 74 | 24.25 | 5487 | passed | passed |
| jv-hard-002 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 31 | 18.16 | 5455 | passed | passed |

## 失败记录

- `jv-test-001`: tests_failed_single
- `py-hard-001`: tests_failed_single
- `py-hard-002`: tests_failed_single
- `py-hard-003`: tests_failed_single

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `8ac51bb1-5594-4e47-84b2-c061400abd7f` |
| `examples/sample-python` | `c2a0030f-2d48-46c9-a97b-a86f9521718c` |

## Agent Run ID

- `py-bug-001`: `05b0447e-3dc7-41dc-8c02-b12418c7519f`
- `py-bug-002`: `c229e726-1dc9-4933-bf8a-803597de2895`
- `py-feat-001`: `e6475d9b-310b-48d3-bd3c-d6d9462e4216`
- `py-feat-002`: `1fcdccec-504d-4fbc-90a0-bf28dffbef54`
- `py-ref-001`: `9ff69cf3-4248-43e7-95e0-79216b2a787c`
- `py-test-001`: `5e96b108-4683-47d4-8267-359c4c05fcad`
- `jv-bug-001`: `b7f3f602-bc36-413e-8645-b42e42a950f7`
- `jv-bug-002`: `b3e6c46b-33dd-4a0b-b131-7315118be1b3`
- `jv-feat-001`: `b1e17def-13cc-46d6-a4d4-12a100cb585c`
- `jv-ref-001`: `750ff6fd-7ce9-4233-ab1e-50e63f06916b`
- `jv-test-001`: `fc396d61-48ba-4ca2-824d-6fd4643db7f0`
- `py-hard-001`: `7390cd7a-54f5-4d6c-a45f-7281beea8808`
- `py-hard-002`: `2efd570d-f41b-478a-9f61-6dadd767c355`
- `py-hard-003`: `5d7c8b92-015f-4c5d-8c5f-5697002b6d79`
- `jv-hard-001`: `255f5f1f-4d0c-43c8-8f03-cd66596a0afc`
- `jv-hard-002`: `6910030b-bab4-41f2-a1aa-6dd84063c492`
