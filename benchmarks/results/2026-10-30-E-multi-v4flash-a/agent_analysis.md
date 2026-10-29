# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-10-30-E-multi-v4flash-a` |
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
| 完成数 | 14 |
| 成功率（测试通过 + 已落盘） | 0.8750 |
| 平均返工轮数 | 0.56 |
| tokens 总数 | 158134 |
| 平均耗时 (s) | 31.07 |
| 平均人工介入 | 1.88 |
| 平均 diff 行数 | 38.94 |
| 落盘后测试通过率 | 0.8750 |
| Reviewer 驳回次数 | 9 |
| 测试失败次数 | 10 |
| Reviewer 振荡任务数 | 3 |
| 工具调用总数 | 0 |
| 委派总数 | 0 |
| 预算耗尽任务数 | 0 |
| 平均引用数 | 8.00 |
| 平均步骤数 | 6.69 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 29 | 20.35 | 5643 | passed | passed |
| py-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 25 | 18.36 | 5236 | passed | passed |
| py-feat-001 | feature | completed | 1 | 1 | 1 | 1 | 1 | 0 | 0 | 0 | both | 2 | 35 | 36.54 | 12156 | passed | passed |
| py-feat-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 26 | 20.33 | 5741 | passed | passed |
| py-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 17 | 18.27 | 6443 | passed | passed |
| py-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 25 | 16.29 | 5525 | passed | passed |
| jv-bug-001 | bugfix | completed | 1 | 1 | 1 | 1 | 1 | 0 | 0 | 0 | both | 2 | 29 | 36.59 | 14320 | passed | passed |
| jv-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 12 | 24.41 | 6909 | passed | passed |
| jv-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 14 | 24.36 | 7422 | passed | passed |
| jv-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 27 | 22.32 | 6014 | passed | passed |
| jv-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 27 | 26.38 | 6621 | passed | passed |
| py-hard-001 | feature | completed | 1 | 1 | 2 | 2 | 2 | 0 | 0 | 0 | both | 2 | 67 | 60.68 | 14922 | passed | passed |
| py-hard-002 | feature | failed | 0 | 0 | 2 | 2 | 3 | 0 | 0 | 0 | both+tests | 1 | 64 | 50.62 | 18545 | patch_failed | - |
| py-hard-003 | feature | failed | 0 | 0 | 2 | 2 | 3 | 0 | 0 | 0 | both+tests | 1 | 59 | 52.63 | 17279 | patch_failed | - |
| jv-hard-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 74 | 26.39 | 8751 | passed | passed |
| jv-hard-002 | refactor | completed | 1 | 1 | 1 | 1 | 0 | 0 | 0 | 0 | reviewer | 2 | 93 | 42.58 | 16607 | passed | passed |

## 失败记录

- `py-hard-002`: review_or_tests_not_passed
- `py-hard-003`: review_or_tests_not_passed

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `c2e8c87d-0d1c-4821-bda6-8b96fcbabde6` |
| `examples/sample-python` | `1b168f12-1215-4461-962f-d3252a9d1172` |

## Agent Run ID

- `py-bug-001`: `239461db-5017-4d77-9d9e-7b9010ad654c`
- `py-bug-002`: `056d2a07-73a1-4e31-9cff-17d0b4c54535`
- `py-feat-001`: `e9b3a2d3-a257-413b-b8e8-12f359e8f5d2`
- `py-feat-002`: `d3acda48-2c62-4f76-985c-14d15447e8a0`
- `py-ref-001`: `8bee3d93-bd37-45ee-a0e0-829018bb356d`
- `py-test-001`: `d1606508-6f09-4ce3-840c-74cd4909bc03`
- `jv-bug-001`: `47bce704-75bf-4ccc-91ca-8fc8cd8c1b74`
- `jv-bug-002`: `1d540277-301a-476e-ac7d-0a682fa40198`
- `jv-feat-001`: `8e7dc849-ded0-44c8-bbc5-512302768452`
- `jv-ref-001`: `d2b53871-5138-4569-9252-cd1778c5d9db`
- `jv-test-001`: `a6a1da57-cff7-4f24-a0cd-2c36feebf7e4`
- `py-hard-001`: `fc1c5ef6-293e-4d0a-a593-c82b79db4815`
- `py-hard-002`: `10841b1c-5038-4be0-85e4-af76ac04e700`
- `py-hard-003`: `0538160e-ecf0-43f7-905b-0f707a7b2e6b`
- `jv-hard-001`: `6ece7a7e-451f-4814-90da-65b3837148aa`
- `jv-hard-002`: `fd3acf23-b6be-42a8-b071-d60c7bf27c25`
