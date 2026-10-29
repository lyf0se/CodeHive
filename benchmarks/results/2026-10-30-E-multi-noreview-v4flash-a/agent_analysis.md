# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-10-30-E-multi-noreview-v4flash-a` |
| arm | `multi-noreview` |
| agent_mode | `multi` |
| reviewer | `off` |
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
| 平均返工轮数 | 0.62 |
| tokens 总数 | 134293 |
| 平均耗时 (s) | 27.14 |
| 平均人工介入 | 1.81 |
| 平均 diff 行数 | 35.12 |
| 落盘后测试通过率 | 0.8125 |
| Reviewer 驳回次数 | 0 |
| 测试失败次数 | 13 |
| Reviewer 振荡任务数 | 0 |
| 工具调用总数 | 0 |
| 委派总数 | 0 |
| 预算耗尽任务数 | 0 |
| 平均引用数 | 8.00 |
| 平均步骤数 | 5.25 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 27 | 18.25 | 4876 | passed | passed |
| py-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 24 | 18.30 | 4285 | passed | passed |
| py-feat-001 | feature | completed | 1 | 1 | 1 | 0 | 1 | 0 | 0 | 0 | tests | 2 | 38 | 28.43 | 10362 | passed | passed |
| py-feat-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 27 | 14.27 | 4860 | passed | passed |
| py-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 18 | 18.25 | 5766 | passed | passed |
| py-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 22 | 20.30 | 4815 | passed | passed |
| jv-bug-001 | bugfix | completed | 1 | 1 | 1 | 0 | 1 | 0 | 0 | 0 | tests | 2 | 28 | 30.50 | 12061 | passed | passed |
| jv-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 12 | 18.41 | 5584 | passed | passed |
| jv-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 14 | 24.47 | 6122 | passed | passed |
| jv-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 25 | 14.26 | 4452 | passed | passed |
| jv-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 27 | 22.28 | 5175 | passed | passed |
| py-hard-001 | feature | failed | 0 | 0 | 2 | 0 | 3 | 0 | 0 | 0 | tests | 1 | 70 | 48.61 | 10844 | patch_failed | - |
| py-hard-002 | feature | failed | 0 | 0 | 2 | 0 | 3 | 0 | 0 | 0 | tests | 1 | 10 | 32.38 | 14222 | patch_failed | - |
| py-hard-003 | feature | failed | 0 | 0 | 2 | 0 | 3 | 0 | 0 | 0 | tests | 1 | 82 | 38.47 | 14447 | patch_failed | - |
| jv-hard-001 | feature | completed | 1 | 1 | 1 | 0 | 1 | 0 | 0 | 0 | tests | 2 | 98 | 48.58 | 14269 | passed | passed |
| jv-hard-002 | refactor | completed | 1 | 1 | 1 | 0 | 1 | 0 | 0 | 0 | tests | 2 | 40 | 38.40 | 12153 | passed | passed |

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

- `py-bug-001`: `9c4d9185-8e27-441f-a3df-099c7a98cc25`
- `py-bug-002`: `8f8fa42f-f0ee-45f9-8897-e80d84f483e3`
- `py-feat-001`: `98418fa7-6187-4e1a-a36b-147e142d5c43`
- `py-feat-002`: `b9bbd58d-2780-41cb-af4e-4fec46c359ab`
- `py-ref-001`: `129b35fb-db3e-4e47-a34e-8f0d0cec4c8b`
- `py-test-001`: `62296b25-f771-4d8e-86c1-fe08c5db5854`
- `jv-bug-001`: `a388d90b-2862-402e-ada5-88bc49a09445`
- `jv-bug-002`: `81a62b0d-d275-41ad-9aa0-fe90e83cc617`
- `jv-feat-001`: `19574af0-c766-4f99-a9ff-2ec38bc2daca`
- `jv-ref-001`: `9f37fc4c-b558-4f06-b791-4aaa4089ca44`
- `jv-test-001`: `a81a2f41-4408-44ff-a61a-e442ef7a9321`
- `py-hard-001`: `37d6154c-b05b-4198-9106-9f76e064b1a0`
- `py-hard-002`: `20f70141-595e-4f1f-a745-d44a8823caca`
- `py-hard-003`: `0b0d035d-5cb1-44a0-9300-c686a4c8fd04`
- `jv-hard-001`: `d0f92fe4-be17-483a-ba72-ee658eb9da9f`
- `jv-hard-002`: `cd01da18-c8aa-4eca-9a0f-c0d6c87ecc58`
