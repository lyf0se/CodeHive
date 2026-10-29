# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-10-30-E-supervisor-v07a` |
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
| 完成数 | 14 |
| 成功率（测试通过 + 已落盘） | 0.8750 |
| 平均返工轮数 | 0.00 |
| tokens 总数 | 282259 |
| 平均耗时 (s) | 60.45 |
| 平均人工介入 | 0.88 |
| 平均 diff 行数 | 32.81 |
| 落盘后测试通过率 | 0.8750 |
| Reviewer 驳回次数 | 0 |
| 测试失败次数 | 0 |
| Reviewer 振荡任务数 | 0 |
| 工具调用总数 | 110 |
| 委派总数 | 21 |
| 预算耗尽任务数 | 2 |
| 平均引用数 | 8.25 |
| 平均步骤数 | 13.75 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 6 | 1 | 0 | - | 1 | 30 | 48.46 | 15328 | passed | passed |
| py-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 6 | 1 | 0 | - | 1 | 27 | 42.34 | 13716 | passed | passed |
| py-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 6 | 1 | 0 | - | 1 | 9 | 40.30 | 14387 | passed | passed |
| py-feat-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 7 | 1 | 0 | - | 1 | 25 | 46.45 | 16959 | passed | passed |
| py-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 7 | 1 | 0 | - | 1 | 16 | 68.59 | 19764 | passed | passed |
| py-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 6 | 1 | 0 | - | 1 | 23 | 44.36 | 14665 | passed | passed |
| jv-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 6 | 1 | 0 | - | 1 | 30 | 50.34 | 14862 | passed | passed |
| jv-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 6 | 1 | 0 | - | 1 | 12 | 46.37 | 14423 | passed | passed |
| jv-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 6 | 1 | 0 | - | 1 | 14 | 44.38 | 14470 | passed | passed |
| jv-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 5 | 1 | 0 | - | 1 | 24 | 50.47 | 12441 | passed | passed |
| jv-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 7 | 1 | 0 | - | 1 | 27 | 54.65 | 18062 | passed | passed |
| py-hard-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 6 | 1 | 0 | - | 1 | 118 | 58.65 | 16765 | passed | passed |
| py-hard-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 6 | 1 | 0 | - | 1 | 57 | 54.53 | 14700 | passed | passed |
| py-hard-003 | feature | failed | 0 | 0 | 0 | 0 | 0 | 12 | 3 | 1 | - | 0 | 0 | 145.46 | 32932 | - | - |
| jv-hard-001 | feature | failed | 0 | 0 | 0 | 0 | 0 | 12 | 4 | 1 | - | 0 | 29 | 113.13 | 33527 | failed | - |
| jv-hard-002 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 6 | 1 | 0 | - | 1 | 84 | 58.71 | 15258 | passed | passed |

## 失败记录

- `py-hard-003`: no_patch
- `jv-hard-001`: tests_failed_supervisor

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `1832f3e8-08bd-4571-825a-3b06b5171765` |
| `examples/sample-python` | `e1429107-8073-4ff5-ac42-e628efca2483` |

## Agent Run ID

- `py-bug-001`: `2f583096-a722-4a38-bf07-6abb85533689`
- `py-bug-002`: `3d81b6b6-93bd-4913-974f-0bc9d7a7169e`
- `py-feat-001`: `3247b243-2d60-4956-b19d-13bb1f4422c1`
- `py-feat-002`: `935ecc82-025e-48ee-977d-4ee098e5f29b`
- `py-ref-001`: `1076c61c-d4af-49e6-8ede-ff9c4d34d7e9`
- `py-test-001`: `6b993f21-6bea-417d-913d-ae211ba3b407`
- `jv-bug-001`: `220f9f2e-df25-42f8-a3f8-94749885eb9f`
- `jv-bug-002`: `c08fc4db-dd44-499e-8f9f-faa7f315bee0`
- `jv-feat-001`: `d834001a-7b50-46f1-ae45-ca0590773e8b`
- `jv-ref-001`: `5368c525-f0b2-492e-a65a-5ea43b579f36`
- `jv-test-001`: `b070c79b-fc59-4c5f-938f-ce55413b3bb2`
- `py-hard-001`: `0ac71370-79cd-4375-9845-735fd5a4d1bc`
- `py-hard-002`: `47b595c5-751e-4c33-9d20-1403e2e48d1a`
- `py-hard-003`: `4d1832b6-cb0c-4210-9059-3e7d5bf120e2`
- `jv-hard-001`: `346b3ed9-ae9a-404a-8971-8ad9bd6a1336`
- `jv-hard-002`: `7834e8cb-3cf5-4d6e-a3e9-dae752dcd391`
