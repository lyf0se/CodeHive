# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-11-03-G1-spark-full-fixed2-r2` |
| arm | `G1` |
| agent_mode | `multi` |
| reviewer | `off` |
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
| 完成数 | 15 |
| 成功率（测试通过 + 已落盘） | 0.9375 |
| 平均返工轮数 | 0.44 |
| tokens 总数 | 219889 |
| 平均耗时 (s) | 88.84 |
| 平均人工介入 | 1.94 |
| 平均 diff 行数 | 65.69 |
| 落盘后测试通过率 | 0.9375 |
| Reviewer 驳回次数 | 0 |
| 测试失败次数 | 8 |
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
| py-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 64 | 50.88 | 8564 | passed | passed |
| py-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 32 | 58.81 | 8372 | passed | passed |
| py-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 52 | 56.79 | 9331 | passed | passed |
| py-feat-002 | feature | completed | 1 | 1 | 1 | 0 | 1 | 0 | 0 | 0 | tests | 2 | 73 | 87.17 | 16770 | passed | passed |
| py-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 17 | 58.81 | 10170 | passed | passed |
| py-test-001 | test | completed | 1 | 1 | 1 | 0 | 1 | 0 | 0 | 0 | tests | 2 | 22 | 66.70 | 15146 | passed | passed |
| jv-bug-001 | bugfix | completed | 1 | 1 | 1 | 0 | 1 | 0 | 0 | 0 | tests | 2 | 106 | 151.73 | 20730 | passed | passed |
| jv-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 33 | 58.88 | 10129 | passed | passed |
| jv-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 71 | 70.83 | 10875 | passed | passed |
| jv-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 20 | 60.80 | 11001 | passed | passed |
| jv-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 29 | 44.70 | 9546 | passed | passed |
| py-hard-001 | feature | failed | 0 | 0 | 2 | 0 | 3 | 0 | 0 | 0 | tests | 1 | 123 | 159.74 | 25666 | failed | - |
| py-hard-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 63 | 52.78 | 9414 | passed | passed |
| py-hard-003 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 94 | 109.14 | 11573 | passed | passed |
| jv-hard-001 | feature | completed | 1 | 1 | 2 | 0 | 2 | 0 | 0 | 0 | tests | 2 | 112 | 232.51 | 30593 | passed | passed |
| jv-hard-002 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 140 | 101.20 | 12009 | passed | passed |

## 失败记录

- `py-hard-001`: review_or_tests_not_passed

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `3cf4176e-a1b3-40a2-bb33-279dbdac3b28` |
| `examples/sample-python` | `10f87293-29e9-4bae-a8a0-065d56979d6f` |

## Agent Run ID

- `py-bug-001`: `ff78649a-289e-4e8c-953c-01f4f0fd182d`
- `py-bug-002`: `65b39fb8-eb17-464e-a87b-97b74d60e763`
- `py-feat-001`: `1be62e6b-a214-4192-b2e5-4f3c550a9cd5`
- `py-feat-002`: `71c9bb08-67db-40ee-a88b-f55ae61e5e19`
- `py-ref-001`: `a0b8d71b-2b34-4f27-a281-e84344a08aeb`
- `py-test-001`: `a3ee8251-cb1a-4943-8492-08fd83b991cb`
- `jv-bug-001`: `8bc7c8b3-25bc-4a42-9373-2ececb53c815`
- `jv-bug-002`: `86974ec9-b686-4ea4-9809-3def7b62829f`
- `jv-feat-001`: `67aa8602-b403-4e6c-89b0-ae3f042d93dc`
- `jv-ref-001`: `49618192-7aa2-476f-8dd3-fe9ec4909be8`
- `jv-test-001`: `bd01380a-ebc6-4649-aecb-156cc7c70b38`
- `py-hard-001`: `1aa59467-57f3-4c48-9d13-ebc061993816`
- `py-hard-002`: `469a53ca-da15-49c1-869a-9decd8cca2dc`
- `py-hard-003`: `a1a291f6-7217-42b0-924e-058635f0c585`
- `jv-hard-001`: `e7da0c37-5662-4134-bdb5-28c4d6d09622`
- `jv-hard-002`: `6e866105-5c9d-465c-a903-b0347238d295`
