# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-11-02-G1-multi-noreview-spec-r2` |
| arm | `G1` |
| agent_mode | `multi` |
| reviewer | `off` |
| spec | `on` |
| approve | `auto` |
| workspace | `examples/sample-java+examples/sample-python` |
| tasks | `agent_tasks.json` (v0.4) |
| 对话模型 | `qwen/qwen3.8-flash` |
| 角色模型 | `{}` |
| 向量模型 | `qwen-dashscope/text-embedding-v4` |
| prompt_version | `orchestrator-inline-v0.1` |

## 汇总

| 指标 | 值 |
|---|---:|
| 任务数 | 16 |
| 完成数 | 13 |
| 成功率（测试通过 + 已落盘） | 0.8125 |
| 平均返工轮数 | 0.44 |
| tokens 总数 | 153559 |
| 平均耗时 (s) | 24.97 |
| 平均人工介入 | 1.81 |
| 平均 diff 行数 | 38.62 |
| 落盘后测试通过率 | 0.8125 |
| Reviewer 驳回次数 | 0 |
| 测试失败次数 | 10 |
| Reviewer 振荡任务数 | 0 |
| 工具调用总数 | 0 |
| 委派总数 | 0 |
| 预算耗尽任务数 | 0 |
| 平均引用数 | 8.00 |
| 平均步骤数 | 4.88 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 28 | 18.45 | 6203 | passed | passed |
| py-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 29 | 20.36 | 6113 | passed | passed |
| py-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 15 | 20.50 | 6537 | passed | passed |
| py-feat-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 27 | 22.40 | 6293 | passed | passed |
| py-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 17 | 16.39 | 6605 | passed | passed |
| py-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 25 | 22.41 | 6345 | passed | passed |
| jv-bug-001 | bugfix | failed | 0 | 0 | 2 | 0 | 3 | 0 | 0 | 0 | tests | 1 | 30 | 26.39 | 17631 | patch_failed | - |
| jv-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 12 | 22.54 | 7179 | passed | passed |
| jv-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 55 | 28.58 | 7421 | passed | passed |
| jv-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 21 | 18.43 | 7365 | passed | passed |
| jv-test-001 | test | failed | 0 | 0 | 2 | 0 | 3 | 0 | 0 | 0 | tests | 1 | 38 | 34.50 | 20604 | patch_failed | - |
| py-hard-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 130 | 32.59 | 8919 | passed | passed |
| py-hard-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 63 | 20.38 | 7119 | passed | passed |
| py-hard-003 | feature | failed | 0 | 0 | 2 | 0 | 3 | 0 | 0 | 0 | tests | 1 | 45 | 36.55 | 17668 | patch_failed | - |
| jv-hard-001 | feature | completed | 1 | 1 | 1 | 0 | 1 | 0 | 0 | 0 | tests | 2 | 48 | 32.54 | 13588 | passed | passed |
| jv-hard-002 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 35 | 26.50 | 7969 | passed | passed |

## 失败记录

- `jv-bug-001`: review_or_tests_not_passed
- `jv-test-001`: review_or_tests_not_passed
- `py-hard-003`: review_or_tests_not_passed

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `8ac51bb1-5594-4e47-84b2-c061400abd7f` |
| `examples/sample-python` | `63cd56e5-9a7f-4b3a-9c04-f2d15f9ec2d7` |

## Agent Run ID

- `py-bug-001`: `b9bed519-bb30-4121-a363-69eb17d0ab2f`
- `py-bug-002`: `e1938104-4b88-4826-ad43-2ce9e2980117`
- `py-feat-001`: `7a2a9f28-311c-4bea-971e-ec5026af9c0c`
- `py-feat-002`: `bc7ccf39-7710-4477-9dd5-28b0f7cdd455`
- `py-ref-001`: `0e777874-b942-4072-993d-b6baa4e5f8ab`
- `py-test-001`: `04d0af71-3d39-4bc3-a72b-d61819f9a853`
- `jv-bug-001`: `5e555d27-cfe1-49fb-bd42-51fc119bb36b`
- `jv-bug-002`: `cf2599da-bb65-46bf-888b-ee6942ebc1fd`
- `jv-feat-001`: `ff2660c2-d88b-4dd6-a3be-c18f07334305`
- `jv-ref-001`: `21c4cf93-ea71-4438-9c27-8aa04dcc1173`
- `jv-test-001`: `293eb64f-32f6-48e6-a7e6-b2d3f08d224f`
- `py-hard-001`: `00e93dfc-da0d-4667-884c-24d8777c65ad`
- `py-hard-002`: `82444850-e59b-48d6-87c4-6769c3f0252d`
- `py-hard-003`: `6fcbf3d3-ab3f-4c75-a21b-0f5c77832de4`
- `jv-hard-001`: `dc83ab27-96a0-4199-a8c8-55a090ddb6bd`
- `jv-hard-002`: `f8d91474-6649-4690-9174-5f3f4653fc84`
