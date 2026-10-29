# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-10-30-E-multi-v06` |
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
| 完成数 | 11 |
| 成功率（测试通过 + 已落盘） | 0.6875 |
| 平均返工轮数 | 0.56 |
| tokens 总数 | 113152 |
| 平均耗时 (s) | 94.27 |
| 平均人工介入 | 1.69 |
| 平均 diff 行数 | 29.94 |
| 落盘后测试通过率 | 0.6875 |
| Reviewer 驳回次数 | 10 |
| 测试失败次数 | 8 |
| Reviewer 振荡任务数 | 1 |
| 工具调用总数 | 0 |
| 委派总数 | 0 |
| 预算耗尽任务数 | 0 |
| 平均引用数 | 5.50 |
| 平均步骤数 | 6.31 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 30 | 22.27 | 5526 | passed | passed |
| py-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 28 | 24.38 | 5257 | passed | passed |
| py-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 9 | 18.28 | 5424 | passed | passed |
| py-feat-002 | feature | completed | 1 | 1 | 2 | 1 | 1 | 0 | 0 | 0 | reviewer+tests | 2 | 26 | 290.43 | 14611 | passed | passed |
| py-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 26 | 32.52 | 6490 | passed | passed |
| py-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 26 | 28.32 | 5744 | passed | passed |
| jv-bug-001 | bugfix | failed | 0 | 0 | 2 | 3 | 3 | 0 | 0 | 0 | both | 1 | 29 | 171.32 | 4407 | patch_failed | - |
| jv-bug-002 | bugfix | completed | 1 | 1 | 2 | 2 | 0 | 0 | 0 | 0 | reviewer | 2 | 12 | 254.31 | 19303 | passed | passed |
| jv-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 14 | 48.52 | 7332 | passed | passed |
| jv-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 26 | 34.35 | 5729 | passed | passed |
| jv-test-001 | test | completed | 1 | 1 | 1 | 1 | 1 | 0 | 0 | 0 | both | 2 | 23 | 42.59 | 14399 | passed | passed |
| py-hard-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 109 | 48.59 | 8231 | passed | passed |
| py-hard-002 | feature | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 0 | 133.24 | 373 | - | - |
| py-hard-003 | feature | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 0 | 133.11 | 379 | - | - |
| jv-hard-001 | feature | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 0 | 34.33 | 369 | - | - |
| jv-hard-002 | refactor | failed | 0 | 0 | 2 | 3 | 3 | 0 | 0 | 0 | both | 1 | 121 | 191.83 | 9578 | patch_failed | - |

## 失败记录

- `jv-bug-001`: review_or_tests_not_passed
- `py-hard-002`: coder_failed: LLM request failed: 
- `py-hard-003`: coder_failed: LLM request failed: 
- `jv-hard-001`: coder_failed: LLM request failed: Server disconnected without sending a response.
- `jv-hard-002`: review_or_tests_not_passed

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `1832f3e8-08bd-4571-825a-3b06b5171765` |
| `examples/sample-python` | `e1429107-8073-4ff5-ac42-e628efca2483` |

## Agent Run ID

- `py-bug-001`: `2b769179-a5ce-4b51-892c-0735971193b8`
- `py-bug-002`: `b991a4c9-a962-4a08-ae2b-05a261d65317`
- `py-feat-001`: `3ae566d4-d74f-4d3e-9f26-e29d3aeb12f4`
- `py-feat-002`: `a1e3b772-6789-43e3-bf08-2de17667d8c7`
- `py-ref-001`: `21fffa8f-63e5-4d6a-bd57-63daae822d25`
- `py-test-001`: `0e019994-1352-4a7b-955c-264c6fab2c80`
- `jv-bug-001`: `14ce3553-5253-48af-bf26-9f537e8b5017`
- `jv-bug-002`: `6127f3a8-a050-495d-b390-ff4badb63e4b`
- `jv-feat-001`: `c26758a0-b428-45f2-9af1-2d85fa894a18`
- `jv-ref-001`: `acb12bbd-1ab1-49a1-9ccc-de57070425ff`
- `jv-test-001`: `a3dc8a7f-7111-4909-be16-322b7b835775`
- `py-hard-001`: `c9efc327-c03b-4a1a-a1e9-d930f101b3cd`
- `py-hard-002`: `890504c9-9c52-4258-abe0-300321a04aee`
- `py-hard-003`: `fe8dc9a9-648f-4c0c-baf4-38efeceda0fb`
- `jv-hard-001`: `8d3303e1-2f9d-42f4-a943-049bbc9500d9`
- `jv-hard-002`: `034e2fa9-447e-4fb7-a30f-fd41e507a415`
