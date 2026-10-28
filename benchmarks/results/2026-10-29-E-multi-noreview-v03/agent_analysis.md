# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-10-29-E-multi-noreview-v03` |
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
| 平均返工轮数 | 0.27 |
| tokens 总数 | 67522 |
| 平均耗时 (s) | 25.87 |
| 平均人工介入 | 2.00 |
| 平均 diff 行数 | 22.55 |
| 落盘后测试通过率 | 1.0000 |
| 平均引用数 | 8.00 |
| 平均步骤数 | 4.55 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---|---|
| py-bug-001 | bugfix | completed | 1 | 1 | 0 | 2 | 30 | 20.37 | 4719 | passed | passed |
| py-bug-002 | bugfix | completed | 1 | 1 | 0 | 2 | 28 | 24.37 | 4377 | passed | passed |
| py-feat-001 | feature | completed | 1 | 1 | 0 | 2 | 9 | 18.29 | 4772 | passed | passed |
| py-feat-002 | feature | completed | 1 | 1 | 0 | 2 | 26 | 20.38 | 4553 | passed | passed |
| py-ref-001 | refactor | completed | 1 | 1 | 0 | 2 | 26 | 22.34 | 5126 | passed | passed |
| py-test-001 | test | completed | 1 | 1 | 2 | 2 | 24 | 50.73 | 14626 | passed | passed |
| jv-bug-001 | bugfix | completed | 1 | 1 | 0 | 2 | 34 | 26.52 | 4403 | passed | passed |
| jv-bug-002 | bugfix | completed | 1 | 1 | 0 | 2 | 12 | 22.38 | 5542 | passed | passed |
| jv-feat-001 | feature | completed | 1 | 1 | 0 | 2 | 14 | 22.33 | 4946 | passed | passed |
| jv-ref-001 | refactor | completed | 1 | 1 | 0 | 2 | 24 | 22.43 | 4309 | passed | passed |
| jv-test-001 | test | completed | 1 | 1 | 1 | 2 | 21 | 34.48 | 10149 | passed | passed |

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `1832f3e8-08bd-4571-825a-3b06b5171765` |
| `examples/sample-python` | `e1429107-8073-4ff5-ac42-e628efca2483` |

## Agent Run ID

- `py-bug-001`: `c479836e-1768-4595-82c6-45a0fc262c79`
- `py-bug-002`: `251938ad-190c-4c0b-be31-369174571809`
- `py-feat-001`: `a17de6ff-2e95-4dfe-8b72-0bf957d30e2b`
- `py-feat-002`: `473fc336-28e4-4460-bacc-bfa62f1a13c0`
- `py-ref-001`: `97a43c52-dde4-4e0f-a1cf-fff34af42c8e`
- `py-test-001`: `da92ec33-61cd-40a3-aa60-31cf31310ae1`
- `jv-bug-001`: `507d25c8-c40c-47b9-a3aa-d953e8ebb607`
- `jv-bug-002`: `0d4347b4-c635-4263-981b-d207d1f4e07c`
- `jv-feat-001`: `4b23d8c9-5da4-49b9-8ccc-6c94ed75442f`
- `jv-ref-001`: `b9070a9a-f622-4587-967e-40acdac43a98`
- `jv-test-001`: `7492d429-1a9a-4699-8656-6335b92340a7`
