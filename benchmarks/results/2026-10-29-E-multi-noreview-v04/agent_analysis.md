# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-10-29-E-multi-noreview-v04` |
| arm | `multi-noreview` |
| agent_mode | `multi` |
| reviewer | `off` |
| approve | `auto` |
| workspace | `examples/sample-java+examples/sample-python` |
| tasks | `agent_tasks.json` (v0.3) |
| 对话模型 | `qwen/qwen3.7-plus` |
| 向量模型 | `qwen/qwen3.7-text-embedding` |
| prompt_version | `orchestrator-inline-v0.1` |

## 汇总

| 指标 | 值 |
|---|---:|
| 任务数 | 11 |
| 完成数 | 11 |
| 成功率（测试通过 + 已落盘） | 1.0000 |
| 平均返工轮数 | 0.18 |
| tokens 总数 | 62214 |
| 平均耗时 (s) | 25.33 |
| 平均人工介入 | 2.00 |
| 平均 diff 行数 | 23.45 |
| 落盘后测试通过率 | 1.0000 |
| Reviewer 驳回次数 | 0 |
| 测试失败次数 | 2 |
| Reviewer 振荡任务数 | 0 |
| 平均引用数 | 8.00 |
| 平均步骤数 | 4.36 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | - | 2 | 30 | 26.49 | 4745 | passed | passed |
| py-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | - | 2 | 28 | 24.45 | 4465 | passed | passed |
| py-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | - | 2 | 12 | 16.36 | 4754 | passed | passed |
| py-feat-002 | feature | completed | 1 | 1 | 1 | 0 | 1 | tests | 2 | 26 | 28.41 | 8858 | passed | passed |
| py-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | - | 2 | 38 | 28.39 | 5258 | passed | passed |
| py-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | - | 2 | 26 | 22.30 | 4837 | passed | passed |
| jv-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | - | 2 | 30 | 24.41 | 4358 | passed | passed |
| jv-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | - | 2 | 12 | 24.38 | 5510 | passed | passed |
| jv-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | - | 2 | 14 | 24.42 | 5040 | passed | passed |
| jv-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | - | 2 | 21 | 24.41 | 4286 | passed | passed |
| jv-test-001 | test | completed | 1 | 1 | 1 | 0 | 1 | tests | 2 | 21 | 34.62 | 10103 | passed | passed |

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `1832f3e8-08bd-4571-825a-3b06b5171765` |
| `examples/sample-python` | `e1429107-8073-4ff5-ac42-e628efca2483` |

## Agent Run ID

- `py-bug-001`: `b9f9fa0b-5633-4907-8ccf-c3393b1e2624`
- `py-bug-002`: `647ec789-cb40-4ccc-843d-e3439949faac`
- `py-feat-001`: `6fb400fd-6b17-4f04-b551-a381020b3bae`
- `py-feat-002`: `ded73b47-e756-4c2b-8ef3-adf8eac9367d`
- `py-ref-001`: `edd24baf-9598-4f05-a6c6-243f8b35aff5`
- `py-test-001`: `7f41fb36-1482-43c0-a76f-342629313d4b`
- `jv-bug-001`: `b5ffa463-e58f-4aa3-8d76-8518f858492d`
- `jv-bug-002`: `1fb61453-4318-460f-bd8b-4795e217cdb9`
- `jv-feat-001`: `f86416a9-37f2-4d26-9508-eeea56700d00`
- `jv-ref-001`: `a9da9018-733b-45c2-96bd-b89dd27e7f05`
- `jv-test-001`: `ee7b8f0d-f011-4e9e-8a1b-77011ab36e6b`
