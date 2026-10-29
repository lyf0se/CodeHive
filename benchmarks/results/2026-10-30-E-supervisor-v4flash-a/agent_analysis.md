# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-10-30-E-supervisor-v4flash-a` |
| arm | `supervisor` |
| agent_mode | `supervisor` |
| reviewer | `n/a` |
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
| 平均返工轮数 | 0.00 |
| tokens 总数 | 283524 |
| 平均耗时 (s) | 60.74 |
| 平均人工介入 | 0.94 |
| 平均 diff 行数 | 38.50 |
| 落盘后测试通过率 | 0.9375 |
| Reviewer 驳回次数 | 0 |
| 测试失败次数 | 0 |
| Reviewer 振荡任务数 | 0 |
| 工具调用总数 | 117 |
| 委派总数 | 25 |
| 预算耗尽任务数 | 1 |
| 平均引用数 | 10.38 |
| 平均步骤数 | 13.62 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 5 | 1 | 0 | - | 1 | 26 | 36.49 | 11417 | passed | passed |
| py-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 5 | 1 | 0 | - | 1 | 29 | 52.63 | 11149 | passed | passed |
| py-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 8 | 1 | 0 | - | 1 | 19 | 56.67 | 16105 | passed | passed |
| py-feat-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 7 | 1 | 0 | - | 1 | 51 | 46.52 | 12484 | passed | passed |
| py-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 6 | 1 | 0 | - | 1 | 18 | 50.65 | 16174 | passed | passed |
| py-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 6 | 1 | 0 | - | 1 | 20 | 36.74 | 12947 | passed | passed |
| jv-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 5 | 1 | 0 | - | 1 | 31 | 34.46 | 11154 | passed | passed |
| jv-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 6 | 1 | 0 | - | 1 | 12 | 36.51 | 10969 | passed | passed |
| jv-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 5 | 1 | 0 | - | 1 | 14 | 36.48 | 10461 | passed | passed |
| jv-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 6 | 2 | 0 | - | 1 | 22 | 42.51 | 14575 | passed | passed |
| jv-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 6 | 1 | 0 | - | 1 | 27 | 46.61 | 12520 | passed | passed |
| py-hard-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 11 | 3 | 0 | - | 1 | 92 | 141.70 | 37197 | passed | passed |
| py-hard-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 8 | 1 | 0 | - | 1 | 66 | 50.59 | 20229 | passed | passed |
| py-hard-003 | feature | completed | 1 | 1 | 0 | 0 | 0 | 10 | 3 | 0 | - | 1 | 52 | 76.84 | 25088 | passed | passed |
| jv-hard-001 | feature | failed | 0 | 0 | 0 | 0 | 0 | 12 | 4 | 1 | - | 0 | 34 | 139.38 | 33476 | failed | - |
| jv-hard-002 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 11 | 2 | 0 | - | 1 | 103 | 87.04 | 27579 | passed | passed |

## 失败记录

- `jv-hard-001`: tests_failed_supervisor

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `c2e8c87d-0d1c-4821-bda6-8b96fcbabde6` |
| `examples/sample-python` | `1b168f12-1215-4461-962f-d3252a9d1172` |

## Agent Run ID

- `py-bug-001`: `902c7112-de7f-44a1-ae56-c09f770c88ac`
- `py-bug-002`: `75eb4b4c-2c13-4e14-a398-9237a41c079b`
- `py-feat-001`: `c22d5c07-ea95-496c-b3d0-e42414e563a2`
- `py-feat-002`: `0b40fc6c-7403-42e4-89f6-7403b7f429c5`
- `py-ref-001`: `4e798ed2-991c-402b-acdc-a8db487ba937`
- `py-test-001`: `1fc7d1c4-ce46-441a-87bf-b1d582588836`
- `jv-bug-001`: `ef31e6f5-7500-4985-ba85-75834bd316c3`
- `jv-bug-002`: `f71b5946-82a9-4571-bf25-5aa7e32a7868`
- `jv-feat-001`: `a5227ec1-fff0-4cef-a2c5-db6c9d5b9f93`
- `jv-ref-001`: `f49cebc6-6392-4979-9c99-2d313c5f1a00`
- `jv-test-001`: `eeb63680-3221-4370-b898-1e205fd53912`
- `py-hard-001`: `e26f2b74-b154-40e2-87b7-c88b53b4e6e8`
- `py-hard-002`: `83f36425-796c-407d-a8bd-b63c8f4f9559`
- `py-hard-003`: `fb599004-cb3d-4d17-a4bc-801e79ed6cf3`
- `jv-hard-001`: `39157551-705c-4c68-ba56-76a7941a446c`
- `jv-hard-002`: `c52a2553-fd0d-4f0a-bd70-a6961098d1e2`
