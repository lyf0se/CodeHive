# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-10-29-E-single-v03` |
| arm | `single` |
| agent_mode | `single` |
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
| 完成数 | 10 |
| 成功率（测试通过 + 已落盘） | 0.9091 |
| 平均返工轮数 | 0.00 |
| tokens 总数 | 48575 |
| 平均耗时 (s) | 14.37 |
| 平均人工介入 | 0.91 |
| 平均 diff 行数 | 22.64 |
| 落盘后测试通过率 | 0.9091 |
| 平均引用数 | 8.00 |
| 平均步骤数 | 3.00 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---|---|
| py-bug-001 | bugfix | completed | 1 | 1 | 0 | 1 | 30 | 12.18 | 4346 | passed | passed |
| py-bug-002 | bugfix | completed | 1 | 1 | 0 | 1 | 28 | 14.20 | 4028 | passed | passed |
| py-feat-001 | feature | completed | 1 | 1 | 0 | 1 | 9 | 12.15 | 4350 | passed | passed |
| py-feat-002 | feature | completed | 1 | 1 | 0 | 1 | 25 | 12.23 | 4187 | passed | passed |
| py-ref-001 | refactor | completed | 1 | 1 | 0 | 1 | 19 | 14.20 | 4707 | passed | passed |
| py-test-001 | test | completed | 1 | 1 | 0 | 1 | 23 | 16.16 | 4370 | passed | passed |
| jv-bug-001 | bugfix | completed | 1 | 1 | 0 | 1 | 30 | 18.20 | 3994 | passed | passed |
| jv-bug-002 | bugfix | completed | 1 | 1 | 0 | 1 | 13 | 14.20 | 5140 | passed | passed |
| jv-feat-001 | feature | completed | 1 | 1 | 0 | 1 | 14 | 16.20 | 4675 | passed | passed |
| jv-ref-001 | refactor | completed | 1 | 1 | 0 | 1 | 26 | 16.14 | 3952 | passed | passed |
| jv-test-001 | test | failed | 0 | 0 | 0 | 0 | 32 | 12.17 | 4826 | patch_failed | - |

## 失败记录

- `jv-test-001`: tests_failed_single

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `1832f3e8-08bd-4571-825a-3b06b5171765` |
| `examples/sample-python` | `e1429107-8073-4ff5-ac42-e628efca2483` |

## Agent Run ID

- `py-bug-001`: `bd444f3f-f6ff-4430-9d65-47b676d9b79d`
- `py-bug-002`: `967af817-f618-4c3b-936a-fd9d891e4bc9`
- `py-feat-001`: `c4fd052b-dc35-49cc-aad1-a3cd2873b762`
- `py-feat-002`: `f5e06386-5042-4104-8eee-816c1463bfd0`
- `py-ref-001`: `1dab8b51-a5ba-4364-9409-f8489aaee837`
- `py-test-001`: `59bc6379-0b70-4313-8755-c31cccb86288`
- `jv-bug-001`: `8b3dddfc-c2aa-4243-adcb-1299244b9355`
- `jv-bug-002`: `ce24800f-9c9c-4c49-a141-4207e602552e`
- `jv-feat-001`: `98f0298d-9c3f-4836-bc0e-8f4865b0bad9`
- `jv-ref-001`: `1a9cf4f6-b6cb-4dd5-aea7-fcbd67d2cfac`
- `jv-test-001`: `026df8ad-3de5-4e1a-a2b6-dca5569576b3`
