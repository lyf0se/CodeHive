# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-11-03-G0-fix3-targeted` |
| arm | `G0-fix3` |
| agent_mode | `multi` |
| reviewer | `off` |
| spec | `off` |
| approve | `auto` |
| workspace | `examples/sample-java+examples/sample-python` |
| tasks | `agent_tasks_g_fix.json` (v0.4-g-fix) |
| 对话模型 | `qwen/qwen3.8-flash` |
| 角色模型 | `{}` |
| 向量模型 | `qwen-dashscope/text-embedding-v4` |
| prompt_version | `orchestrator-inline-v0.1` |

## 汇总

| 指标 | 值 |
|---|---:|
| 任务数 | 4 |
| 完成数 | 2 |
| 成功率（测试通过 + 已落盘） | 0.5000 |
| 平均返工轮数 | 1.00 |
| tokens 总数 | 43658 |
| 平均耗时 (s) | 24.99 |
| 平均人工介入 | 1.50 |
| 平均 diff 行数 | 49.50 |
| 落盘后测试通过率 | 0.5000 |
| Reviewer 驳回次数 | 0 |
| 测试失败次数 | 6 |
| Reviewer 振荡任务数 | 0 |
| 工具调用总数 | 0 |
| 委派总数 | 0 |
| 预算耗尽任务数 | 0 |
| 平均引用数 | 8.00 |
| 平均步骤数 | 6.00 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| jv-bug-001 | bugfix | failed | 0 | 0 | 2 | 0 | 3 | 0 | 0 | 0 | tests | 1 | 29 | 24.45 | 15642 | patch_failed | - |
| jv-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 40 | 18.48 | 6257 | passed | passed |
| py-hard-003 | feature | failed | 0 | 0 | 2 | 0 | 3 | 0 | 0 | 0 | tests | 1 | 52 | 36.57 | 14877 | patch_failed | - |
| jv-hard-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 77 | 20.47 | 6882 | passed | passed |

## 失败记录

- `jv-bug-001`: review_or_tests_not_passed
- `py-hard-003`: review_or_tests_not_passed

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `8ac51bb1-5594-4e47-84b2-c061400abd7f` |
| `examples/sample-python` | `63cd56e5-9a7f-4b3a-9c04-f2d15f9ec2d7` |

## Agent Run ID

- `jv-bug-001`: `315bfa83-9da3-4f51-9dbb-3cef8bbe48c5`
- `jv-test-001`: `3b950edf-663c-441e-8b51-1c6dd6e8c8ac`
- `py-hard-003`: `d0f01dec-6674-469d-8d48-1de469e390ac`
- `jv-hard-001`: `7d807602-ec7a-4df5-829d-2fcb30130082`
