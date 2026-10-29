# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-10-30-E-multi-noreview-v06` |
| arm | `multi-noreview` |
| agent_mode | `multi` |
| reviewer | `off` |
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
| 完成数 | 15 |
| 成功率（测试通过 + 已落盘） | 0.9375 |
| 平均返工轮数 | 0.31 |
| tokens 总数 | 115583 |
| 平均耗时 (s) | 31.53 |
| 平均人工介入 | 1.94 |
| 平均 diff 行数 | 38.06 |
| 落盘后测试通过率 | 0.9375 |
| Reviewer 驳回次数 | 0 |
| 测试失败次数 | 6 |
| Reviewer 振荡任务数 | 0 |
| 工具调用总数 | 0 |
| 委派总数 | 0 |
| 预算耗尽任务数 | 0 |
| 平均引用数 | 8.00 |
| 平均步骤数 | 4.62 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 30 | 20.24 | 4713 | passed | passed |
| py-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 28 | 20.36 | 4371 | passed | passed |
| py-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 9 | 22.37 | 4786 | passed | passed |
| py-feat-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 25 | 22.37 | 4580 | passed | passed |
| py-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 26 | 22.23 | 5687 | passed | passed |
| py-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 26 | 26.35 | 4845 | passed | passed |
| jv-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 33 | 28.36 | 4436 | passed | passed |
| jv-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 12 | 22.31 | 5611 | passed | passed |
| jv-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 14 | 24.32 | 6016 | passed | passed |
| jv-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 26 | 34.48 | 4703 | passed | passed |
| jv-test-001 | test | completed | 1 | 1 | 1 | 0 | 1 | 0 | 0 | 0 | tests | 2 | 25 | 34.41 | 12108 | passed | passed |
| py-hard-001 | feature | completed | 1 | 1 | 1 | 0 | 1 | 0 | 0 | 0 | tests | 2 | 105 | 60.82 | 12929 | passed | passed |
| py-hard-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 52 | 26.34 | 5061 | passed | passed |
| py-hard-003 | feature | failed | 0 | 0 | 2 | 0 | 3 | 0 | 0 | 0 | tests | 1 | 34 | 46.43 | 15231 | failed | - |
| jv-hard-001 | feature | completed | 1 | 1 | 1 | 0 | 1 | 0 | 0 | 0 | tests | 2 | 85 | 56.63 | 14114 | passed | passed |
| jv-hard-002 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 79 | 36.49 | 6392 | passed | passed |

## 失败记录

- `py-hard-003`: review_or_tests_not_passed

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `1832f3e8-08bd-4571-825a-3b06b5171765` |
| `examples/sample-python` | `e1429107-8073-4ff5-ac42-e628efca2483` |

## Agent Run ID

- `py-bug-001`: `eb138c85-42ae-4963-8f5e-0177bed15337`
- `py-bug-002`: `9ded51c8-281b-4cbb-85d1-0a825338edc2`
- `py-feat-001`: `521d0016-d5f7-4b22-9d38-6d712434b5f0`
- `py-feat-002`: `83eecf53-a205-4ef6-ab86-cbb7e1b55d57`
- `py-ref-001`: `9be2c6e1-0a17-49b2-b21d-360002807d41`
- `py-test-001`: `788239b6-097e-465e-95d9-4f513f8f52f8`
- `jv-bug-001`: `035b194a-b9bb-4751-be30-d432f98de0f9`
- `jv-bug-002`: `536ff820-cb47-4af0-989d-1eb28c8a116e`
- `jv-feat-001`: `50f4d336-885e-43b0-a927-40063f9e9421`
- `jv-ref-001`: `ec647ffc-558a-42d2-881e-8bc6f866ad96`
- `jv-test-001`: `359cea1e-2436-4689-b919-49a454cbe727`
- `py-hard-001`: `da1f356c-8cb0-4791-9e59-452c88bf36cd`
- `py-hard-002`: `d2cd8638-f070-4650-83c1-86fc63dadcac`
- `py-hard-003`: `78466250-5ac1-42d9-a556-c66270ce3524`
- `jv-hard-001`: `098fd18c-e460-4b2b-93a3-f902d37cd066`
- `jv-hard-002`: `1898c1d5-c492-4ea4-b415-e1923634ba50`
