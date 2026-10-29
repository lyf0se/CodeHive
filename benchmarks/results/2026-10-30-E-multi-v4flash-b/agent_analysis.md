# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-10-30-E-multi-v4flash-b` |
| arm | `multi` |
| agent_mode | `multi` |
| reviewer | `on` |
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
| 完成数 | 13 |
| 成功率（测试通过 + 已落盘） | 0.8125 |
| 平均返工轮数 | 0.69 |
| tokens 总数 | 173580 |
| 平均耗时 (s) | 33.54 |
| 平均人工介入 | 1.81 |
| 平均 diff 行数 | 36.88 |
| 落盘后测试通过率 | 0.8125 |
| Reviewer 驳回次数 | 13 |
| 测试失败次数 | 12 |
| Reviewer 振荡任务数 | 1 |
| 工具调用总数 | 0 |
| 委派总数 | 0 |
| 预算耗尽任务数 | 0 |
| 平均引用数 | 8.00 |
| 平均步骤数 | 7.06 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 25 | 16.33 | 5565 | passed | passed |
| py-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 27 | 20.44 | 5258 | passed | passed |
| py-feat-001 | feature | completed | 1 | 1 | 1 | 1 | 1 | 0 | 0 | 0 | both | 2 | 32 | 32.51 | 12151 | passed | passed |
| py-feat-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 28 | 20.38 | 5710 | passed | passed |
| py-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 20 | 24.51 | 6655 | passed | passed |
| py-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 22 | 18.44 | 5450 | passed | passed |
| jv-bug-001 | bugfix | completed | 1 | 1 | 1 | 1 | 1 | 0 | 0 | 0 | both | 2 | 34 | 34.57 | 14377 | passed | passed |
| jv-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 12 | 24.44 | 6945 | passed | passed |
| jv-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 14 | 22.41 | 7450 | passed | passed |
| jv-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 32 | 22.30 | 6055 | passed | passed |
| jv-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 29 | 30.46 | 6703 | passed | passed |
| py-hard-001 | feature | failed | 0 | 0 | 2 | 3 | 3 | 0 | 0 | 0 | both | 1 | 86 | 60.72 | 14959 | patch_failed | - |
| py-hard-002 | feature | failed | 0 | 0 | 2 | 2 | 3 | 0 | 0 | 0 | both+tests | 1 | 64 | 52.77 | 17197 | patch_failed | - |
| py-hard-003 | feature | failed | 0 | 0 | 2 | 3 | 3 | 0 | 0 | 0 | both | 1 | 68 | 50.81 | 17530 | patch_failed | - |
| jv-hard-001 | feature | completed | 1 | 1 | 1 | 1 | 1 | 0 | 0 | 0 | both | 2 | 9 | 42.53 | 16820 | passed | passed |
| jv-hard-002 | refactor | completed | 1 | 1 | 2 | 2 | 0 | 0 | 0 | 0 | reviewer | 2 | 88 | 62.95 | 24755 | passed | passed |

## 失败记录

- `py-hard-001`: review_or_tests_not_passed
- `py-hard-002`: review_or_tests_not_passed
- `py-hard-003`: review_or_tests_not_passed

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `c2e8c87d-0d1c-4821-bda6-8b96fcbabde6` |
| `examples/sample-python` | `1b168f12-1215-4461-962f-d3252a9d1172` |

## Agent Run ID

- `py-bug-001`: `6db7c6d9-3d54-42a4-9522-0edb7197f483`
- `py-bug-002`: `c3bbb639-9b04-4627-94c8-4950e468b8fa`
- `py-feat-001`: `3660deee-5d02-4938-8d87-8c948c6f4f28`
- `py-feat-002`: `3b69e54c-aed5-406b-959c-11721677e92e`
- `py-ref-001`: `9a29798d-ae38-431f-ac23-3a00bb0ce4e6`
- `py-test-001`: `fcb0c3ac-5b9a-4773-9b78-cd1b492840c2`
- `jv-bug-001`: `d10be3b9-0589-4cf0-bb51-f519618a075d`
- `jv-bug-002`: `81607f2d-2da5-4bbc-83e9-3e10616f47cd`
- `jv-feat-001`: `2409b1dd-f088-4a31-9125-e42e4e029c0f`
- `jv-ref-001`: `84c3767d-0623-412a-aeea-dbcf48bf4704`
- `jv-test-001`: `06997ed1-0c10-4a40-941d-ce33a899d513`
- `py-hard-001`: `4e6ac7f3-0451-43a8-bc4e-6d4a80bfd4df`
- `py-hard-002`: `028a4a11-a384-4caa-b940-1e0d4d5b2e53`
- `py-hard-003`: `2baf8ac6-4641-4850-9d4a-72f76fc20394`
- `jv-hard-001`: `d59d2def-27bb-4b25-907c-f37d44552ea3`
- `jv-hard-002`: `7a7a78c2-3486-4a2e-b3ca-71a7bcb18075`
