# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-11-02-G0-multi-noreview-nospec` |
| arm | `G0` |
| agent_mode | `multi` |
| reviewer | `off` |
| spec | `off` |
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
| 成功率（测试通过 + 已落盘） | 0.0000 |
| 平均返工轮数 | 0.25 |
| tokens 总数 | 108310 |
| 平均耗时 (s) | 18.03 |
| 平均人工介入 | 1.94 |
| 平均 diff 行数 | 40.19 |
| 落盘后测试通过率 | 0.0000 |
| Reviewer 驳回次数 | 0 |
| 测试失败次数 | 5 |
| Reviewer 振荡任务数 | 0 |
| 工具调用总数 | 0 |
| 委派总数 | 0 |
| 预算耗尽任务数 | 0 |
| 平均引用数 | 8.00 |
| 平均步骤数 | 4.50 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-bug-001 | bugfix | completed | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 25 | 12.50 | 4647 | passed | queued |
| py-bug-002 | bugfix | completed | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 24 | 12.57 | 4347 | passed | queued |
| py-feat-001 | feature | completed | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 15 | 14.53 | 4918 | passed | queued |
| py-feat-002 | feature | completed | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 27 | 12.47 | 4642 | passed | queued |
| py-ref-001 | refactor | completed | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 19 | 12.48 | 5053 | passed | queued |
| py-test-001 | test | completed | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 26 | 10.41 | 4884 | passed | queued |
| jv-bug-001 | bugfix | completed | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 29 | 18.52 | 5267 | passed | queued |
| jv-bug-002 | bugfix | completed | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 12 | 16.59 | 5606 | passed | queued |
| jv-feat-001 | feature | completed | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 14 | 18.64 | 5255 | passed | queued |
| jv-ref-001 | refactor | completed | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 27 | 16.60 | 5950 | passed | queued |
| jv-test-001 | test | completed | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 36 | 18.52 | 6187 | passed | queued |
| py-hard-001 | feature | completed | 1 | 0 | 2 | 0 | 2 | 0 | 0 | 0 | tests | 2 | 118 | 44.73 | 20355 | passed | queued |
| py-hard-002 | feature | completed | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 56 | 14.48 | 5146 | passed | queued |
| py-hard-003 | feature | failed | 0 | 0 | 2 | 0 | 3 | 0 | 0 | 0 | tests | 1 | 49 | 20.39 | 13671 | patch_failed | - |
| jv-hard-001 | feature | completed | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 75 | 20.51 | 5872 | passed | queued |
| jv-hard-002 | refactor | completed | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 91 | 24.51 | 6510 | passed | queued |

## 失败记录

- `py-hard-003`: review_or_tests_not_passed

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `8ac51bb1-5594-4e47-84b2-c061400abd7f` |
| `examples/sample-python` | `63cd56e5-9a7f-4b3a-9c04-f2d15f9ec2d7` |

## Agent Run ID

- `py-bug-001`: `64a497b6-c69b-42a5-9305-57ca6f3309f0`
- `py-bug-002`: `ed38956b-90c7-48e7-937e-188272c04693`
- `py-feat-001`: `3280fcbc-75e2-48e7-a44e-cd6f3dd555ef`
- `py-feat-002`: `30564ded-90ba-4b0f-82db-b7c2e0be39dc`
- `py-ref-001`: `515dbf78-b3b5-47a3-ba13-a012ac2f724b`
- `py-test-001`: `87a2b775-ab53-4c42-a349-48b1b0761423`
- `jv-bug-001`: `1bf6b2df-058a-487a-8232-c99760314acc`
- `jv-bug-002`: `039a4448-93c2-4f88-89c4-e2e675aea076`
- `jv-feat-001`: `795f5673-edf6-41d8-a949-5749c965b0c1`
- `jv-ref-001`: `4845a66a-db2c-4038-8c7c-8199272e9c26`
- `jv-test-001`: `b72fe54b-02a1-47ab-b42f-4c64cd26d7a0`
- `py-hard-001`: `7706d054-3e9c-411c-a619-bbf6eb481978`
- `py-hard-002`: `c2567748-554b-4b65-b2a9-01ab942a049c`
- `py-hard-003`: `a2e1e0ff-7514-4639-a85e-f7b59a64534f`
- `jv-hard-001`: `cf74558b-5171-4038-a9d8-433bd0659acd`
- `jv-hard-002`: `506f9f2a-2d95-4176-91ce-d8d4ae53a3ea`
