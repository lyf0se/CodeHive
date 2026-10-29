# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-10-30-E-single-v4flash-a` |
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
| tokens 总数 | 77712 |
| 平均耗时 (s) | 12.31 |
| 平均人工介入 | 0.75 |
| 平均 diff 行数 | 34.50 |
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
| py-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 26 | 10.14 | 4467 | passed | passed |
| py-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 28 | 10.17 | 4114 | passed | passed |
| py-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 25 | 10.20 | 4775 | passed | passed |
| py-feat-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 27 | 10.12 | 4528 | passed | passed |
| py-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 19 | 10.22 | 5332 | passed | passed |
| py-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 22 | 8.22 | 4385 | passed | passed |
| jv-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 30 | 14.21 | 5823 | passed | passed |
| jv-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 12 | 14.21 | 5190 | passed | passed |
| jv-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 14 | 12.22 | 5773 | passed | passed |
| jv-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 21 | 10.18 | 4172 | passed | passed |
| jv-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 27 | 12.19 | 4846 | passed | passed |
| py-hard-001 | feature | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 0 | 90 | 16.18 | 3534 | patch_failed | - |
| py-hard-002 | feature | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 0 | 48 | 12.18 | 4371 | failed | - |
| py-hard-003 | feature | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 0 | 59 | 12.12 | 4625 | patch_failed | - |
| jv-hard-001 | feature | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 0 | 72 | 18.27 | 6321 | failed | - |
| jv-hard-002 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 32 | 16.15 | 5456 | passed | passed |

## 失败记录

- `py-hard-001`: tests_failed_single
- `py-hard-002`: tests_failed_single
- `py-hard-003`: tests_failed_single
- `jv-hard-001`: tests_failed_single

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `c2e8c87d-0d1c-4821-bda6-8b96fcbabde6` |
| `examples/sample-python` | `1b168f12-1215-4461-962f-d3252a9d1172` |

## Agent Run ID

- `py-bug-001`: `4dbd9f95-3714-4ca0-9cbd-84bbe7864393`
- `py-bug-002`: `4452cc88-e8d1-4951-b04a-b311b4a57932`
- `py-feat-001`: `d4924891-8568-4c5b-a589-1975976e7b50`
- `py-feat-002`: `e45a58b8-7e72-4a46-94a7-5bc3d2e4566f`
- `py-ref-001`: `d6821b2a-8adb-435a-80d7-909c5011ca3b`
- `py-test-001`: `20f7ebfa-9d9b-4af4-b17c-88e6d5281bb5`
- `jv-bug-001`: `83519023-ce2d-4abd-abda-4ad9d8fc196e`
- `jv-bug-002`: `66f2448d-32b2-4258-8c44-36e1235cecdc`
- `jv-feat-001`: `3db34b34-bb9e-4327-b40d-64db521e9c64`
- `jv-ref-001`: `c83c2fae-13d6-4d07-88d9-c925d1198462`
- `jv-test-001`: `2894529c-c23d-4c76-a515-d7c08766bd18`
- `py-hard-001`: `aedbfb2a-1423-4388-a5d7-82d851574506`
- `py-hard-002`: `7d62ecf7-edbb-4fb0-87f9-b1b0615026a3`
- `py-hard-003`: `78660a17-09e1-49a7-97f3-2b1ab911f0ed`
- `jv-hard-001`: `b1fffc9f-8501-45e0-89e7-8e470f3a6188`
- `jv-hard-002`: `f9d0c8f3-8965-4168-a7da-bf1c026e8516`
