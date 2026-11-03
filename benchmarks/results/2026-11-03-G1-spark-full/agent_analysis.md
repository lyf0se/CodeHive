# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-11-03-G1-spark-full` |
| arm | `G1` |
| agent_mode | `multi` |
| reviewer | `off` |
| spec | `on` |
| approve | `auto` |
| workspace | `examples/sample-java+examples/sample-python` |
| tasks | `agent_tasks.json` (v0.4) |
| 对话模型 | `xfyun/spark-x2.6` |
| 角色模型 | `{}` |
| 向量模型 | `qwen-dashscope/text-embedding-v4` |
| prompt_version | `orchestrator-inline-v0.1` |

## 汇总

| 指标 | 值 |
|---|---:|
| 任务数 | 16 |
| 完成数 | 14 |
| 成功率（测试通过 + 已落盘） | 0.8750 |
| 平均返工轮数 | 0.38 |
| tokens 总数 | 200475 |
| 平均耗时 (s) | 89.52 |
| 平均人工介入 | 1.88 |
| 平均 diff 行数 | 59.81 |
| 落盘后测试通过率 | 0.8750 |
| Reviewer 驳回次数 | 0 |
| 测试失败次数 | 7 |
| Reviewer 振荡任务数 | 0 |
| 工具调用总数 | 0 |
| 委派总数 | 0 |
| 预算耗尽任务数 | 0 |
| 平均引用数 | 7.50 |
| 平均步骤数 | 4.69 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 74 | 46.79 | 7997 | passed | passed |
| py-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 32 | 60.76 | 8074 | passed | passed |
| py-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 68 | 78.96 | 10017 | passed | passed |
| py-feat-002 | feature | completed | 1 | 1 | 1 | 0 | 1 | 0 | 0 | 0 | tests | 2 | 74 | 139.03 | 17134 | passed | passed |
| py-ref-001 | refactor | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 0 | 50.67 | 2733 | - | - |
| py-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 20 | 52.90 | 8928 | passed | passed |
| jv-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 30 | 66.78 | 9902 | passed | passed |
| jv-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 33 | 46.68 | 9040 | passed | passed |
| jv-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 38 | 62.82 | 10197 | passed | passed |
| jv-ref-001 | refactor | completed | 1 | 1 | 1 | 0 | 1 | 0 | 0 | 0 | tests | 2 | 24 | 74.14 | 20293 | passed | passed |
| jv-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 41 | 71.03 | 10208 | passed | passed |
| py-hard-001 | feature | completed | 1 | 1 | 2 | 0 | 2 | 0 | 0 | 0 | tests | 2 | 152 | 167.88 | 23575 | passed | passed |
| py-hard-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 64 | 84.90 | 10056 | passed | passed |
| py-hard-003 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 74 | 87.01 | 10466 | passed | passed |
| jv-hard-001 | feature | failed | 0 | 0 | 2 | 0 | 3 | 0 | 0 | 0 | tests | 1 | 148 | 261.03 | 31592 | patch_failed | - |
| jv-hard-002 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 85 | 80.87 | 10263 | passed | passed |

## 失败记录

- `py-ref-001`: coder_failed: coder response has no unified diff
- `jv-hard-001`: review_or_tests_not_passed

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `3cf4176e-a1b3-40a2-bb33-279dbdac3b28` |
| `examples/sample-python` | `10f87293-29e9-4bae-a8a0-065d56979d6f` |

## Agent Run ID

- `py-bug-001`: `ed715948-dcea-4b4b-ae40-1f54acd807f2`
- `py-bug-002`: `aad835ad-7831-463f-975f-43963b806b00`
- `py-feat-001`: `32a5b4da-032b-46a2-9527-c916434dff7c`
- `py-feat-002`: `4e00b82c-1046-4c58-9870-1af00759f151`
- `py-ref-001`: `0797cddc-8a9b-4318-aa53-e6accadafe27`
- `py-test-001`: `e5bd91b9-af67-4a2d-9124-e832755c29c2`
- `jv-bug-001`: `fcbcd797-6d27-46f0-941f-acc5904edff6`
- `jv-bug-002`: `a29183a4-d80f-4a77-b3c1-4466d87c5c04`
- `jv-feat-001`: `028c7931-9abe-4a5f-bd83-a07efb5e6683`
- `jv-ref-001`: `6f8b40c4-25d0-431f-be1a-0dec28c8e6f4`
- `jv-test-001`: `715c275c-7071-41d3-8cba-ff2961bcdfae`
- `py-hard-001`: `ed585784-f820-49d5-9f0f-9e310ae4b25a`
- `py-hard-002`: `b0e747e7-86b0-4685-baa4-4a24400c0359`
- `py-hard-003`: `fd1b7d7f-3eea-4567-9561-1de9f7e9587c`
- `jv-hard-001`: `19630dbc-9bba-45b3-8edb-2fbb4ed4b8a4`
- `jv-hard-002`: `1b46a782-3c5a-4ae3-b1c3-473aae5fbccb`
