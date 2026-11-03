# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-11-03-G0-spark-full` |
| arm | `G0` |
| agent_mode | `multi` |
| reviewer | `off` |
| spec | `off` |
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
| 平均返工轮数 | 0.25 |
| tokens 总数 | 136376 |
| 平均耗时 (s) | 46.45 |
| 平均人工介入 | 1.88 |
| 平均 diff 行数 | 52.62 |
| 落盘后测试通过率 | 0.8750 |
| Reviewer 驳回次数 | 0 |
| 测试失败次数 | 5 |
| Reviewer 振荡任务数 | 0 |
| 工具调用总数 | 0 |
| 委派总数 | 0 |
| 预算耗尽任务数 | 0 |
| 平均引用数 | 7.50 |
| 平均步骤数 | 4.44 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 73 | 40.52 | 6885 | passed | passed |
| py-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 31 | 30.59 | 5919 | passed | passed |
| py-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 33 | 34.63 | 7026 | passed | passed |
| py-feat-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 56 | 34.60 | 6710 | passed | passed |
| py-ref-001 | refactor | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 0 | 28.47 | 1954 | - | - |
| py-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 20 | 26.77 | 6014 | passed | passed |
| jv-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 24 | 27.30 | 7900 | passed | passed |
| jv-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 35 | 32.73 | 7490 | passed | passed |
| jv-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 47 | 38.57 | 8323 | passed | passed |
| jv-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 25 | 30.68 | 8512 | passed | passed |
| jv-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 24 | 34.62 | 7445 | passed | passed |
| py-hard-001 | feature | failed | 0 | 0 | 2 | 0 | 3 | 0 | 0 | 0 | tests | 1 | 87 | 127.72 | 13868 | patch_failed | - |
| py-hard-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 64 | 34.77 | 7303 | passed | passed |
| py-hard-003 | feature | completed | 1 | 1 | 1 | 0 | 1 | 0 | 0 | 0 | tests | 2 | 55 | 59.00 | 14019 | passed | passed |
| jv-hard-001 | feature | completed | 1 | 1 | 1 | 0 | 1 | 0 | 0 | 0 | tests | 2 | 134 | 103.41 | 18273 | passed | passed |
| jv-hard-002 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 134 | 58.78 | 8735 | passed | passed |

## 失败记录

- `py-ref-001`: coder_failed: coder response has no unified diff
- `py-hard-001`: review_or_tests_not_passed

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `3cf4176e-a1b3-40a2-bb33-279dbdac3b28` |
| `examples/sample-python` | `10f87293-29e9-4bae-a8a0-065d56979d6f` |

## Agent Run ID

- `py-bug-001`: `a48e783f-92d1-4644-a451-2d3be25a3ecb`
- `py-bug-002`: `2fd4fcd3-7c06-4f3f-8f0f-b29fec60bb2b`
- `py-feat-001`: `01bc3863-bf62-41b3-928c-e63598a04cb2`
- `py-feat-002`: `db857656-030d-4e1e-bd77-a2a3db293b44`
- `py-ref-001`: `812d5e60-9330-44a1-bb1a-9528f044d8e5`
- `py-test-001`: `9c678565-1b0f-40d8-9d18-cf43d14e0800`
- `jv-bug-001`: `6acf5fa0-5809-494c-8bf8-ce0caee070c8`
- `jv-bug-002`: `a30a7dad-acbf-4aa1-ba46-734a4f229a4e`
- `jv-feat-001`: `410fa444-09b3-4476-acd1-f75001f8eb05`
- `jv-ref-001`: `1c38e0ef-d9b8-4eee-95c1-8d2408efe5cb`
- `jv-test-001`: `6a2c8b48-0b35-4d31-bb7a-8e5f5effbeae`
- `py-hard-001`: `e353518f-72ba-4563-99dd-7c922931ae6c`
- `py-hard-002`: `0228e81b-eace-49a3-8250-ae065451589d`
- `py-hard-003`: `262e902f-a4bf-4fbc-8c08-6e561096eba9`
- `jv-hard-001`: `e9775b29-b20f-4755-8c18-215f0d1440a1`
- `jv-hard-002`: `c5e0a221-a533-4c85-bbf8-76379d30eb90`
