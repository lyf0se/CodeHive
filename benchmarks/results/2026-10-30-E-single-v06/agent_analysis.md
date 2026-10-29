# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-10-30-E-single-v06` |
| arm | `single` |
| agent_mode | `single` |
| reviewer | `n/a` |
| approve | `auto` |
| workspace | `examples/sample-java+examples/sample-python` |
| tasks | `agent_tasks.json` (v0.4) |
| 对话模型 | `qwen/qwen3.7-plus` |
| 向量模型 | `qwen/qwen3.7-text-embedding` |
| prompt_version | `orchestrator-inline-v0.1` |

## 汇总

| 指标 | 值 |
|---|---:|
| 任务数 | 16 |
| 完成数 | 12 |
| 成功率（测试通过 + 已落盘） | 0.7500 |
| 平均返工轮数 | 0.00 |
| tokens 总数 | 79824 |
| 平均耗时 (s) | 17.97 |
| 平均人工介入 | 0.75 |
| 平均 diff 行数 | 38.75 |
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
| py-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 30 | 16.25 | 4364 | passed | passed |
| py-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 28 | 16.25 | 4061 | passed | passed |
| py-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 9 | 14.16 | 4372 | passed | passed |
| py-feat-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 25 | 12.24 | 4209 | passed | passed |
| py-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 26 | 18.28 | 5344 | passed | passed |
| py-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 26 | 16.17 | 4463 | passed | passed |
| jv-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 30 | 20.23 | 4107 | passed | passed |
| jv-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 12 | 12.14 | 5254 | passed | passed |
| jv-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 14 | 14.18 | 5636 | passed | passed |
| jv-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 26 | 16.24 | 4289 | passed | passed |
| jv-test-001 | test | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 0 | 37 | 16.20 | 5857 | patch_failed | - |
| py-hard-001 | feature | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 0 | 94 | 22.19 | 5960 | patch_failed | - |
| py-hard-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 57 | 24.31 | 4828 | passed | passed |
| py-hard-003 | feature | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 0 | 54 | 16.20 | 4743 | patch_failed | - |
| jv-hard-001 | feature | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 0 | 73 | 26.27 | 6408 | failed | - |
| jv-hard-002 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 79 | 26.26 | 5929 | passed | passed |

## 失败记录

- `jv-test-001`: tests_failed_single
- `py-hard-001`: tests_failed_single
- `py-hard-003`: tests_failed_single
- `jv-hard-001`: tests_failed_single

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `1832f3e8-08bd-4571-825a-3b06b5171765` |
| `examples/sample-python` | `e1429107-8073-4ff5-ac42-e628efca2483` |

## Agent Run ID

- `py-bug-001`: `d176b1f1-f2d3-4469-b045-e3cd5f5f0739`
- `py-bug-002`: `a1cc3847-2c59-4bbe-9bf1-8f738548065b`
- `py-feat-001`: `2cca2d60-8d4b-4e97-8085-9461d3c49d6e`
- `py-feat-002`: `ad3c465a-e630-4ce6-9747-93136084ee7c`
- `py-ref-001`: `3ba727e6-1685-427b-b45c-36da5522b12c`
- `py-test-001`: `3700e7a7-88de-4504-993a-719424fdd95a`
- `jv-bug-001`: `ee65bba3-fa06-4be7-81b4-6274b5ba012a`
- `jv-bug-002`: `a970ba27-7999-4e14-bb95-a166d2c04917`
- `jv-feat-001`: `c08f98e2-243a-497d-821d-8230757fc589`
- `jv-ref-001`: `2cfecd56-4042-4e6b-85e8-12f6ced21eaa`
- `jv-test-001`: `705f2faa-a426-4860-b752-15a8bc107ef2`
- `py-hard-001`: `4e178965-e070-4806-872b-0d505fbeddfb`
- `py-hard-002`: `1c4b2ed5-6d5c-42b2-a6a5-65d3884cbe44`
- `py-hard-003`: `4345a42f-eefd-47dc-8b1f-6e927bc0652d`
- `jv-hard-001`: `0d0e7071-4948-43b0-94db-c0b6e5aef1cb`
- `jv-hard-002`: `5d091d2f-0dc0-4abc-873f-28310f6d39ce`
