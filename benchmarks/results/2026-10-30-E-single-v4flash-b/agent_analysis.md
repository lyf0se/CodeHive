# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-10-30-E-single-v4flash-b` |
| arm | `single` |
| agent_mode | `single` |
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
| 完成数 | 12 |
| 成功率（测试通过 + 已落盘） | 0.7500 |
| 平均返工轮数 | 0.00 |
| tokens 总数 | 78362 |
| 平均耗时 (s) | 14.09 |
| 平均人工介入 | 0.75 |
| 平均 diff 行数 | 37.94 |
| 落盘后测试通过率 | 0.7500 |
| Reviewer 驳回次数 | 0 |
| 测试失败次数 | 0 |
| Reviewer 振荡任务数 | 0 |
| 工具调用总数 | 0 |
| 委派总数 | 0 |
| 预算耗尽任务数 | 0 |
| 平均引用数 | 8.00 |
| 平均步骤数 | 3.00 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 28 | 10.24 | 4512 | passed | passed |
| py-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 26 | 12.20 | 4071 | passed | passed |
| py-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 32 | 14.18 | 4883 | passed | passed |
| py-feat-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 28 | 16.25 | 4540 | passed | passed |
| py-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 30 | 10.21 | 5419 | passed | passed |
| py-test-001 | test | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 0 | 24 | 10.10 | 4467 | failed | - |
| jv-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 30 | 14.33 | 5835 | passed | passed |
| jv-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 12 | 14.25 | 5233 | passed | passed |
| jv-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 14 | 12.13 | 5761 | passed | passed |
| jv-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 27 | 14.25 | 4205 | passed | passed |
| jv-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 27 | 16.30 | 4840 | passed | passed |
| py-hard-001 | feature | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 0 | 83 | 18.15 | 3415 | patch_failed | - |
| py-hard-002 | feature | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 0 | 66 | 14.16 | 4592 | patch_failed | - |
| py-hard-003 | feature | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 0 | 68 | 12.23 | 4738 | patch_failed | - |
| jv-hard-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 80 | 20.29 | 6403 | passed | passed |
| jv-hard-002 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 32 | 16.20 | 5448 | passed | passed |

## 失败记录

- `py-test-001`: tests_failed_single
- `py-hard-001`: tests_failed_single
- `py-hard-002`: tests_failed_single
- `py-hard-003`: tests_failed_single

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `c2e8c87d-0d1c-4821-bda6-8b96fcbabde6` |
| `examples/sample-python` | `1b168f12-1215-4461-962f-d3252a9d1172` |

## Agent Run ID

- `py-bug-001`: `de75f72b-2e68-4ac1-a484-c122a7a6f4a7`
- `py-bug-002`: `e8d599c0-c373-4bc8-aa85-50bdb330947a`
- `py-feat-001`: `3e6923b7-d939-4414-a001-6a33f3bf958f`
- `py-feat-002`: `55a4aa2e-d9e1-4308-a26b-f8797ca585e3`
- `py-ref-001`: `f78e5483-5358-43f0-b717-3b4421001c8f`
- `py-test-001`: `bd71d79e-5040-4377-9b7d-f184732c40a9`
- `jv-bug-001`: `e45b0352-c733-4e5c-b0cb-645158374876`
- `jv-bug-002`: `a540d335-1bb0-460c-94c0-b541384236b8`
- `jv-feat-001`: `a335975b-d0dd-4588-8cf4-38ab5028d239`
- `jv-ref-001`: `b073ad25-7766-4f68-901d-579729ccd8f1`
- `jv-test-001`: `769ca977-62c0-41ac-8907-4bc92a5784b9`
- `py-hard-001`: `9821a2c2-69c5-4102-ae9e-93cfa49801d3`
- `py-hard-002`: `3c7fe4f3-0162-4e70-86cd-57a262de03de`
- `py-hard-003`: `6d45bdb8-01b7-4ce1-aeb2-7796ffe54dba`
- `jv-hard-001`: `97da3a37-cb92-4e8e-97e6-5fd4f96ce3b8`
- `jv-hard-002`: `11ee33cd-4bb3-491a-bae0-245be261696a`
