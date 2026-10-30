# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-10-30-E-supervisor-fallback-a` |
| arm | `supervisor` |
| agent_mode | `supervisor` |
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
| 完成数 | 15 |
| 成功率（测试通过 + 已落盘） | 0.9375 |
| 平均返工轮数 | 0.00 |
| tokens 总数 | 246626 |
| 平均耗时 (s) | 48.82 |
| 平均人工介入 | 0.94 |
| 平均 diff 行数 | 37.38 |
| 落盘后测试通过率 | 0.9375 |
| Reviewer 驳回次数 | 0 |
| 测试失败次数 | 0 |
| Reviewer 振荡任务数 | 0 |
| 工具调用总数 | 109 |
| 委派总数 | 21 |
| 预算耗尽任务数 | 1 |
| 平均引用数 | 10.38 |
| 平均步骤数 | 12.56 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 6 | 2 | 0 | - | 1 | 28 | 42.51 | 13988 | passed | passed |
| py-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 5 | 1 | 0 | - | 1 | 26 | 40.41 | 11737 | passed | passed |
| py-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 7 | 1 | 0 | - | 1 | 33 | 38.40 | 12240 | passed | passed |
| py-feat-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 6 | 1 | 0 | - | 1 | 24 | 36.36 | 13688 | passed | passed |
| py-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 6 | 1 | 0 | - | 1 | 19 | 40.35 | 16194 | passed | passed |
| py-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 6 | 1 | 0 | - | 1 | 20 | 36.28 | 13307 | passed | passed |
| jv-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 5 | 1 | 0 | - | 1 | 30 | 38.31 | 10681 | passed | passed |
| jv-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 6 | 1 | 0 | - | 1 | 12 | 40.42 | 11857 | passed | passed |
| jv-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 6 | 1 | 0 | - | 1 | 14 | 38.46 | 14768 | passed | passed |
| jv-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 5 | 1 | 0 | - | 1 | 30 | 40.33 | 12780 | passed | passed |
| jv-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 7 | 2 | 0 | - | 1 | 35 | 80.69 | 15665 | passed | passed |
| py-hard-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 7 | 1 | 0 | - | 1 | 122 | 52.44 | 16212 | passed | passed |
| py-hard-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 8 | 1 | 0 | - | 1 | 55 | 48.43 | 17907 | passed | passed |
| py-hard-003 | feature | completed | 1 | 1 | 0 | 0 | 0 | 7 | 1 | 0 | - | 1 | 50 | 42.41 | 13841 | passed | passed |
| jv-hard-001 | feature | failed | 0 | 0 | 0 | 0 | 0 | 12 | 4 | 1 | - | 0 | 68 | 102.78 | 29328 | failed | - |
| jv-hard-002 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 10 | 1 | 0 | - | 1 | 32 | 62.52 | 22433 | passed | passed |

## 失败记录

- `jv-hard-001`: tests_failed_supervisor

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `c2e8c87d-0d1c-4821-bda6-8b96fcbabde6` |
| `examples/sample-python` | `1b168f12-1215-4461-962f-d3252a9d1172` |

## Agent Run ID

- `py-bug-001`: `7c9afa21-c7c7-4290-b81c-c10f7751aee0`
- `py-bug-002`: `8a8e0dd7-6cbd-49d3-951e-c9672c701245`
- `py-feat-001`: `617b6006-8caa-4371-baa2-657bfc532e0a`
- `py-feat-002`: `be922dde-6d6f-4180-b73a-2659782cbc0d`
- `py-ref-001`: `a93d4e26-273f-40b9-9e90-8fa07aab1acd`
- `py-test-001`: `447d7aaa-d692-4064-a3f4-e839615552b7`
- `jv-bug-001`: `4bc179b7-630d-4c98-9a8a-89d749f6c4db`
- `jv-bug-002`: `d5ccb417-f086-4506-9df8-b5adb449fa7b`
- `jv-feat-001`: `ca88fc2b-8d96-473d-a17b-cf343a460943`
- `jv-ref-001`: `08bc06a3-5096-4147-8594-8c0d069f31a6`
- `jv-test-001`: `9870a2d6-455a-4ee5-9421-58ee1ab1b4e4`
- `py-hard-001`: `b9b0a9a1-1c29-40d8-b831-0f6bf921a5a1`
- `py-hard-002`: `f32bc497-a032-4d8d-82f8-5940517d9a44`
- `py-hard-003`: `e6fc7634-8548-43fa-a458-686fff74de6c`
- `jv-hard-001`: `ffd64d9a-3fe9-4af5-86cf-b5e0df0fb333`
- `jv-hard-002`: `78c72823-718a-4e4f-9853-17312e69c8f9`
