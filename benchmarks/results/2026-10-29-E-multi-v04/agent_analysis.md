# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-10-29-E-multi-v04` |
| arm | `multi` |
| agent_mode | `multi` |
| reviewer | `on` |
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
| 平均返工轮数 | 0.09 |
| tokens 总数 | 70559 |
| 平均耗时 (s) | 28.28 |
| 平均人工介入 | 2.00 |
| 平均 diff 行数 | 22.55 |
| 落盘后测试通过率 | 1.0000 |
| Reviewer 驳回次数 | 1 |
| 测试失败次数 | 1 |
| Reviewer 振荡任务数 | 0 |
| 平均引用数 | 8.00 |
| 平均步骤数 | 5.27 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | - | 2 | 30 | 26.50 | 5521 | passed | passed |
| py-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | - | 2 | 28 | 24.39 | 5209 | passed | passed |
| py-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | - | 2 | 9 | 20.37 | 5414 | passed | passed |
| py-feat-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | - | 2 | 26 | 28.44 | 5382 | passed | passed |
| py-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | - | 2 | 28 | 24.47 | 6024 | passed | passed |
| py-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | - | 2 | 26 | 28.55 | 5705 | passed | passed |
| jv-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | - | 2 | 30 | 28.42 | 5793 | passed | passed |
| jv-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | - | 2 | 12 | 24.33 | 6865 | passed | passed |
| jv-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | - | 2 | 14 | 26.49 | 6302 | passed | passed |
| jv-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | - | 2 | 24 | 30.50 | 5795 | passed | passed |
| jv-test-001 | test | completed | 1 | 1 | 1 | 1 | 1 | both | 2 | 21 | 48.66 | 12549 | passed | passed |

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `1832f3e8-08bd-4571-825a-3b06b5171765` |
| `examples/sample-python` | `e1429107-8073-4ff5-ac42-e628efca2483` |

## Agent Run ID

- `py-bug-001`: `f84e04f2-806e-40dd-86fc-9caf1600662e`
- `py-bug-002`: `6a3df9e1-62d6-4b17-b24e-0a2bc7222250`
- `py-feat-001`: `cd42dba4-5a5d-40b0-8e3a-ea2cb9ddc37b`
- `py-feat-002`: `e3c64f14-5392-4a65-bb7e-979200279c19`
- `py-ref-001`: `51dcde35-1603-4624-8f28-5bf60cbe28ef`
- `py-test-001`: `f74f9d11-8c02-4352-97f9-c457bbfe9990`
- `jv-bug-001`: `91b85abb-23ea-41e4-bb05-a2a19e3e7f54`
- `jv-bug-002`: `beda39bb-70ee-4144-96f5-279876fef7e4`
- `jv-feat-001`: `8ca5f572-c32f-40dc-80cd-c7024c927292`
- `jv-ref-001`: `560fe38d-c383-4923-831f-7ce4f810c9be`
- `jv-test-001`: `e9489112-3dd3-41bd-a80c-8173aa56de27`
