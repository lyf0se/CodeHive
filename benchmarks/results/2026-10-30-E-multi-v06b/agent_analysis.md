# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-10-30-E-multi-v06b` |
| arm | `multi` |
| agent_mode | `multi` |
| reviewer | `on` |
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
| 平均返工轮数 | 0.50 |
| tokens 总数 | 159208 |
| 平均耗时 (s) | 37.61 |
| 平均人工介入 | 1.88 |
| 平均 diff 行数 | 37.88 |
| 落盘后测试通过率 | 0.8750 |
| Reviewer 驳回次数 | 7 |
| 测试失败次数 | 9 |
| Reviewer 振荡任务数 | 3 |
| 工具调用总数 | 0 |
| 委派总数 | 0 |
| 预算耗尽任务数 | 0 |
| 平均引用数 | 8.00 |
| 平均步骤数 | 6.50 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 30 | 26.48 | 5530 | passed | passed |
| py-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 30 | 28.52 | 5348 | passed | passed |
| py-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 9 | 20.33 | 5387 | passed | passed |
| py-feat-002 | feature | completed | 1 | 1 | 2 | 1 | 1 | 0 | 0 | 0 | reviewer+tests | 2 | 35 | 52.67 | 17580 | passed | passed |
| py-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 26 | 28.42 | 6567 | passed | passed |
| py-test-001 | test | failed | 0 | 0 | 2 | 2 | 3 | 0 | 0 | 0 | both+tests | 1 | 23 | 52.54 | 17351 | failed | - |
| jv-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 30 | 42.56 | 5945 | passed | passed |
| jv-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 12 | 22.26 | 6945 | passed | passed |
| jv-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 14 | 26.42 | 7335 | passed | passed |
| jv-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 24 | 28.46 | 6129 | passed | passed |
| jv-test-001 | test | completed | 1 | 1 | 1 | 1 | 1 | 0 | 0 | 0 | both | 2 | 21 | 42.62 | 14329 | passed | passed |
| py-hard-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 94 | 34.44 | 7854 | passed | passed |
| py-hard-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 52 | 28.42 | 6142 | passed | passed |
| py-hard-003 | feature | failed | 0 | 0 | 2 | 2 | 3 | 0 | 0 | 0 | both+tests | 1 | 47 | 62.63 | 20184 | patch_failed | - |
| jv-hard-001 | feature | completed | 1 | 1 | 1 | 1 | 1 | 0 | 0 | 0 | both | 2 | 76 | 66.59 | 18198 | passed | passed |
| jv-hard-002 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 83 | 38.41 | 8384 | passed | passed |

## 失败记录

- `py-test-001`: review_or_tests_not_passed
- `py-hard-003`: review_or_tests_not_passed

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `1832f3e8-08bd-4571-825a-3b06b5171765` |
| `examples/sample-python` | `e1429107-8073-4ff5-ac42-e628efca2483` |

## Agent Run ID

- `py-bug-001`: `ace78452-bc96-4a04-b791-dc38d5213956`
- `py-bug-002`: `7f80b2df-bf73-4644-8360-774e2abd1ffa`
- `py-feat-001`: `d2cbd241-1002-4081-967c-a2dda509e860`
- `py-feat-002`: `47b70ebf-6ce0-4913-b506-51bc75bfa0fd`
- `py-ref-001`: `050f2af5-a353-4792-8e45-61f9dbeeb7c2`
- `py-test-001`: `1bfced9c-dc8a-401e-b1fa-6d1888a17284`
- `jv-bug-001`: `b807a6bc-23f5-476d-88e1-ef2d335b9c6e`
- `jv-bug-002`: `d08b3379-3b8e-4135-b7d5-46df3e8d7d10`
- `jv-feat-001`: `e5b103e1-9acd-48c7-a26b-104a022bb8fa`
- `jv-ref-001`: `2824b65a-9537-4bef-8a54-84a70753d2f5`
- `jv-test-001`: `59efe11f-4c7d-4c99-ae67-73383cd4b565`
- `py-hard-001`: `622bfce7-1472-4949-b894-8d0da05783c1`
- `py-hard-002`: `42de6d78-37ee-4d41-a2e8-3a830c9e6d3c`
- `py-hard-003`: `11bfd06a-5282-434e-802b-b0d4b7976899`
- `jv-hard-001`: `d67bdd7f-7086-45c0-bc2e-f144d5c1e18b`
- `jv-hard-002`: `ff631fb8-a525-4c5b-9737-490be11a3d55`
