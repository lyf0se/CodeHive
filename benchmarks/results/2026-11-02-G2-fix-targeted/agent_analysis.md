# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-11-02-G2-fix-targeted` |
| arm | `G2-fix` |
| agent_mode | `multi` |
| reviewer | `on` |
| spec | `on` |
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
| 完成数 | 0 |
| 成功率（测试通过 + 已落盘） | 0.0000 |
| 平均返工轮数 | 1.75 |
| tokens 总数 | 100288 |
| 平均耗时 (s) | 44.15 |
| 平均人工介入 | 1.00 |
| 平均 diff 行数 | 54.50 |
| 落盘后测试通过率 | 0.0000 |
| Reviewer 驳回次数 | 8 |
| 测试失败次数 | 10 |
| Reviewer 振荡任务数 | 0 |
| 工具调用总数 | 0 |
| 委派总数 | 0 |
| 预算耗尽任务数 | 0 |
| 平均引用数 | 6.00 |
| 平均步骤数 | 9.75 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| jv-bug-001 | bugfix | failed | 0 | 0 | 2 | 3 | 3 | 0 | 0 | 0 | both | 1 | 29 | 38.64 | 36801 | patch_failed | - |
| jv-test-001 | test | failed | 0 | 0 | 2 | 1 | 3 | 0 | 0 | 0 | both+tests | 1 | 38 | 48.70 | 33719 | patch_failed | - |
| py-hard-003 | feature | failed | 0 | 0 | 2 | 3 | 3 | 0 | 0 | 0 | both | 1 | 56 | 44.62 | 18426 | patch_failed | - |
| jv-hard-001 | feature | failed | 0 | 0 | 1 | 1 | 1 | 0 | 0 | 0 | both | 1 | 95 | 44.63 | 11342 | patch_failed | - |

## 失败记录

- `jv-bug-001`: review_or_tests_not_passed
- `jv-test-001`: review_or_tests_not_passed
- `py-hard-003`: review_or_tests_not_passed
- `jv-hard-001`: coder_failed: model returned a non-object JSON payload

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `8ac51bb1-5594-4e47-84b2-c061400abd7f` |
| `examples/sample-python` | `63cd56e5-9a7f-4b3a-9c04-f2d15f9ec2d7` |

## Agent Run ID

- `jv-bug-001`: `c7ad561e-ec0f-4ba9-b4da-6472fd0c9509`
- `jv-test-001`: `2dfef9d4-2268-40f1-8bd1-8479ffb11d3f`
- `py-hard-003`: `43252590-d010-4b9c-be5b-eeb56198c338`
- `jv-hard-001`: `68969098-41c1-4bd8-9d4d-1c84bc5ee7c4`
