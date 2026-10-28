# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-10-28-E-smoke-v03` |
| arm | `multi` |
| agent_mode | `multi` |
| reviewer | `on` |
| approve | `auto` |
| workspace | `examples/sample-python` |
| tasks | `agent_smoke_v03.json` (v0.3-smoke) |
| 对话模型 | `qwen/qwen3.7-plus` |
| 向量模型 | `qwen/qwen3.7-text-embedding` |
| prompt_version | `orchestrator-inline-v0.1` |

## 汇总

| 指标 | 值 |
|---|---:|
| 任务数 | 1 |
| 完成数 | 0 |
| 成功率（测试通过 + 已落盘） | 0.0000 |
| 平均返工轮数 | 0.00 |
| tokens 总数 | 0 |
| 平均耗时 (s) | 8.34 |
| 平均人工介入 | 0.00 |
| 平均 diff 行数 | 0.00 |
| 落盘后测试通过率 | 0.0000 |
| 平均引用数 | 0.00 |
| 平均步骤数 | 0.00 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---|---|
| py-bug-001 | bugfix | error | 0 | 0 | 0 | 0 | 0 | 8.34 | 0 | - | - |

## 失败记录

- `py-bug-001`: POST /api/agent-runs/f99dfc7b-42e0-46a1-8479-d2f3888113e1/approve -> HTTP 409: {"error":{"code":"invalid_run_state","message":"run is not waiting for approval","details":{}}}

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-python` | `e1429107-8073-4ff5-ac42-e628efca2483` |

## Agent Run ID

- `py-bug-001`: `f99dfc7b-42e0-46a1-8479-d2f3888113e1`
