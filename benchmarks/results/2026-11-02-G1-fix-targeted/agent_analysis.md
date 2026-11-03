# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-11-02-G1-fix-targeted` |
| arm | `G1-fix` |
| agent_mode | `multi` |
| reviewer | `off` |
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
| 完成数 | 1 |
| 成功率（测试通过 + 已落盘） | 0.2500 |
| 平均返工轮数 | 1.50 |
| tokens 总数 | 48603 |
| 平均耗时 (s) | 44.62 |
| 平均人工介入 | 1.25 |
| 平均 diff 行数 | 82.25 |
| 落盘后测试通过率 | 0.2500 |
| Reviewer 驳回次数 | 0 |
| 测试失败次数 | 8 |
| Reviewer 振荡任务数 | 0 |
| 工具调用总数 | 0 |
| 委派总数 | 0 |
| 预算耗尽任务数 | 0 |
| 平均引用数 | 6.00 |
| 平均步骤数 | 6.75 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| jv-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 30 | 24.53 | 7171 | passed | passed |
| jv-test-001 | test | failed | 0 | 0 | 2 | 0 | 2 | 0 | 0 | 0 | tests | 1 | 41 | 54.65 | 14371 | patch_failed | - |
| py-hard-003 | feature | failed | 0 | 0 | 2 | 0 | 3 | 0 | 0 | 0 | tests | 1 | 55 | 34.47 | 14097 | patch_failed | - |
| jv-hard-001 | feature | failed | 0 | 0 | 2 | 0 | 3 | 0 | 0 | 0 | tests | 1 | 203 | 64.81 | 12964 | patch_failed | - |

## 失败记录

- `jv-test-001`: coder_failed: Unterminated string starting at: line 6 column 11 (char 229)
- `py-hard-003`: review_or_tests_not_passed
- `jv-hard-001`: review_or_tests_not_passed

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `8ac51bb1-5594-4e47-84b2-c061400abd7f` |
| `examples/sample-python` | `63cd56e5-9a7f-4b3a-9c04-f2d15f9ec2d7` |

## Agent Run ID

- `jv-bug-001`: `09f0bf89-570c-4557-a248-c63d78563125`
- `jv-test-001`: `e1339256-75a2-4bde-8946-9f453a3d2e7a`
- `py-hard-003`: `7820933c-d8c4-460f-9c1c-07f8cdb3f81f`
- `jv-hard-001`: `a499b91f-1229-4ebf-a8ef-89a1cf7e7ca4`
