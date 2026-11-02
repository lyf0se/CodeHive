# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-11-02-G0-multi-noreview-nospec-v2` |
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
| 成功率（测试通过 + 已落盘） | 0.9375 |
| 平均返工轮数 | 0.25 |
| tokens 总数 | 109339 |
| 平均耗时 (s) | 17.72 |
| 平均人工介入 | 2.00 |
| 平均 diff 行数 | 39.06 |
| 落盘后测试通过率 | 0.9375 |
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
| py-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 3 | 28 | 12.44 | 4745 | passed | passed |
| py-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 28 | 12.43 | 4385 | passed | passed |
| py-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 15 | 12.43 | 4849 | passed | passed |
| py-feat-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 27 | 12.44 | 4630 | passed | passed |
| py-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 19 | 12.47 | 5076 | passed | passed |
| py-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 22 | 14.41 | 4852 | passed | passed |
| jv-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 30 | 16.43 | 5157 | passed | passed |
| jv-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 12 | 16.48 | 5656 | passed | passed |
| jv-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 14 | 16.52 | 5228 | passed | passed |
| jv-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 27 | 16.49 | 6053 | passed | passed |
| jv-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 29 | 14.41 | 6016 | passed | passed |
| py-hard-001 | feature | completed | 1 | 1 | 2 | 0 | 2 | 0 | 0 | 0 | tests | 2 | 135 | 50.72 | 21056 | passed | passed |
| py-hard-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 57 | 14.44 | 5204 | passed | passed |
| py-hard-003 | feature | failed | 0 | 0 | 2 | 0 | 3 | 0 | 0 | 0 | tests | 1 | 61 | 22.42 | 14533 | patch_failed | - |
| jv-hard-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 31 | 18.44 | 5462 | passed | passed |
| jv-hard-002 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 90 | 20.48 | 6437 | passed | passed |

## 失败记录

- `py-hard-003`: review_or_tests_not_passed

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `8ac51bb1-5594-4e47-84b2-c061400abd7f` |
| `examples/sample-python` | `63cd56e5-9a7f-4b3a-9c04-f2d15f9ec2d7` |

## Agent Run ID

- `py-bug-001`: `72c0e064-2b0c-44a5-a621-f578ec8d497b`
- `py-bug-002`: `e40f23ed-8379-43be-942b-0a79097d8237`
- `py-feat-001`: `a0a9ac0a-fb18-4e7b-aabe-ad66f9e336c3`
- `py-feat-002`: `5b5acd16-66d1-4b49-89ef-cf15d2de7fa6`
- `py-ref-001`: `8f8587fa-6e19-4f03-8721-232d31ee3d6e`
- `py-test-001`: `34984da7-33d0-4363-abc9-daec007f0724`
- `jv-bug-001`: `ccafa0d9-e3fd-4567-aad2-29b5606358ea`
- `jv-bug-002`: `f97f4cb5-421c-4b52-9ac8-aa7a00b70116`
- `jv-feat-001`: `838838bf-cc33-43ba-b1c8-a4e148d1e047`
- `jv-ref-001`: `966860d5-cfe9-46a0-8f15-887eb6d3a52f`
- `jv-test-001`: `6711e6ec-3b02-4741-9e0b-1e5f4ba7fd9e`
- `py-hard-001`: `b711e6d4-3c84-4eb5-9b91-18c5baaf0077`
- `py-hard-002`: `e53b44a4-3e34-456d-91b7-5cb4cf8c1741`
- `py-hard-003`: `a1690681-a2d3-451f-9c47-791554c3346b`
- `jv-hard-001`: `d62d1401-8b59-4341-a77d-afa63aea3761`
- `jv-hard-002`: `d7fc827f-98d1-47fc-8294-40f991e42c10`
