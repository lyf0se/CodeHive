# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-11-03-G2-spark-full-fixed2-r2` |
| arm | `G2` |
| agent_mode | `multi` |
| reviewer | `on` |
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
| 平均返工轮数 | 0.50 |
| tokens 总数 | 422082 |
| 平均耗时 (s) | 102.76 |
| 平均人工介入 | 1.88 |
| 平均 diff 行数 | 64.50 |
| 落盘后测试通过率 | 0.8750 |
| Reviewer 驳回次数 | 7 |
| 测试失败次数 | 10 |
| Reviewer 振荡任务数 | 3 |
| 工具调用总数 | 0 |
| 委派总数 | 0 |
| 预算耗尽任务数 | 0 |
| 平均引用数 | 8.00 |
| 平均步骤数 | 6.50 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 28 | 64.77 | 14864 | passed | passed |
| py-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 29 | 58.73 | 13785 | passed | passed |
| py-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 44 | 54.64 | 15231 | passed | passed |
| py-feat-002 | feature | failed | 0 | 0 | 2 | 2 | 3 | 0 | 0 | 0 | both+tests | 1 | 99 | 173.98 | 44263 | patch_failed | - |
| py-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 82 | 71.06 | 19152 | passed | passed |
| py-test-001 | test | completed | 1 | 1 | 1 | 1 | 1 | 0 | 0 | 0 | both | 2 | 20 | 81.07 | 31766 | passed | passed |
| jv-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 75 | 91.07 | 20327 | passed | passed |
| jv-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 43 | 77.00 | 18836 | passed | passed |
| jv-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 35 | 66.88 | 18892 | passed | passed |
| jv-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 22 | 70.97 | 20657 | passed | passed |
| jv-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 29 | 64.87 | 15548 | passed | passed |
| py-hard-001 | feature | failed | 0 | 0 | 2 | 2 | 3 | 0 | 0 | 0 | both+tests | 1 | 206 | 244.73 | 56379 | failed | - |
| py-hard-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 66 | 71.01 | 17113 | passed | passed |
| py-hard-003 | feature | completed | 1 | 1 | 1 | 1 | 1 | 0 | 0 | 0 | both | 2 | 55 | 123.60 | 35106 | passed | passed |
| jv-hard-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 97 | 93.09 | 19547 | passed | passed |
| jv-hard-002 | refactor | completed | 1 | 1 | 2 | 1 | 2 | 0 | 0 | 0 | both+tests | 2 | 102 | 236.73 | 60616 | passed | passed |

## 失败记录

- `py-feat-002`: review_or_tests_not_passed
- `py-hard-001`: review_or_tests_not_passed

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `3cf4176e-a1b3-40a2-bb33-279dbdac3b28` |
| `examples/sample-python` | `10f87293-29e9-4bae-a8a0-065d56979d6f` |

## Agent Run ID

- `py-bug-001`: `6ee064a5-f117-4d91-a42a-3c164f9994a1`
- `py-bug-002`: `1cefb536-1ab7-48d0-861f-6a4a85d556b5`
- `py-feat-001`: `fe7c78af-f5f9-4005-881c-6bc324c78939`
- `py-feat-002`: `0a9ed1cd-e224-46fa-a6ce-d6c8c24036c5`
- `py-ref-001`: `c714b1fd-75ea-43e9-94ad-e6367c36b90e`
- `py-test-001`: `04b3737d-ade7-4f67-9465-cc9492de6a9f`
- `jv-bug-001`: `b623a91d-4377-4ef6-b944-0bf06e3aa3f7`
- `jv-bug-002`: `5a19b221-5333-4f43-9b8e-891413e81f8f`
- `jv-feat-001`: `c3ef3e8c-b870-4a34-a87b-c47c28fbc116`
- `jv-ref-001`: `b4a4aa11-be61-48ad-82ca-073878a8a6f2`
- `jv-test-001`: `8340c210-774a-46b1-9297-b86e5fff4696`
- `py-hard-001`: `0307777c-328e-4e49-9a10-118dea7e0b03`
- `py-hard-002`: `e4620fca-11c3-42c2-9363-ce6f5da5cac3`
- `py-hard-003`: `33c64f6a-bfb6-49a1-8516-19c63434d2ac`
- `jv-hard-001`: `3c9deb33-1d15-4cc5-837b-a891a1530101`
- `jv-hard-002`: `42cc7f5c-7a33-4c3e-9ae1-7d9f116139b9`
