# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-11-03-G0-fix2-targeted-v2` |
| arm | `G0-fix2` |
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
| 平均返工轮数 | 0.00 |
| tokens 总数 | 13825 |
| 平均耗时 (s) | 16.39 |
| 平均人工介入 | 1.50 |
| 平均 diff 行数 | 30.00 |
| 落盘后测试通过率 | 0.5000 |
| Reviewer 驳回次数 | 0 |
| 测试失败次数 | 0 |
| Reviewer 振荡任务数 | 0 |
| 工具调用总数 | 0 |
| 委派总数 | 0 |
| 预算耗尽任务数 | 0 |
| 平均引用数 | 4.00 |
| 平均步骤数 | 3.50 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| jv-bug-001 | bugfix | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 0 | 12.38 | 304 | - | - |
| jv-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 46 | 16.34 | 6267 | passed | passed |
| py-hard-003 | feature | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 0 | 16.34 | 306 | - | - |
| jv-hard-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 74 | 20.49 | 6948 | passed | passed |

## 失败记录

- `jv-bug-001`: coder_failed: src/main/java/com/codehive/sample/order/OrderRepository.java: context mismatch near line 5
- `py-hard-003`: coder_failed: app/models.py: context mismatch near line 10

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `8ac51bb1-5594-4e47-84b2-c061400abd7f` |
| `examples/sample-python` | `63cd56e5-9a7f-4b3a-9c04-f2d15f9ec2d7` |

## Agent Run ID

- `jv-bug-001`: `f2c8988b-96a2-4ea2-814d-c25dcddc5981`
- `jv-test-001`: `11f1055d-dd29-463c-8bbe-846342e0baad`
- `py-hard-003`: `7efa7cb9-ebfe-4d81-84c9-76eb3673ce8f`
- `jv-hard-001`: `492e2bce-59b9-47c0-a827-d6db0fbfbbf8`
