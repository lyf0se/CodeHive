# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-10-30-E-single-v07a` |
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
| tokens 总数 | 79983 |
| 平均耗时 (s) | 17.44 |
| 平均人工介入 | 0.75 |
| 平均 diff 行数 | 39.56 |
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
| py-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 30 | 12.26 | 4364 | passed | passed |
| py-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 28 | 14.24 | 4050 | passed | passed |
| py-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 9 | 10.14 | 4374 | passed | passed |
| py-feat-002 | feature | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 0 | 25 | 10.09 | 4208 | patch_failed | - |
| py-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 26 | 14.28 | 5347 | passed | passed |
| py-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 23 | 16.21 | 4392 | passed | passed |
| jv-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 30 | 20.22 | 4115 | passed | passed |
| jv-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 12 | 18.24 | 5255 | passed | passed |
| jv-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 14 | 16.18 | 5627 | passed | passed |
| jv-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 24 | 18.17 | 4264 | passed | passed |
| jv-test-001 | test | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 0 | 37 | 12.12 | 5868 | patch_failed | - |
| py-hard-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 109 | 28.24 | 6143 | passed | passed |
| py-hard-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 57 | 20.17 | 4828 | passed | passed |
| py-hard-003 | feature | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 0 | 45 | 16.14 | 4670 | patch_failed | - |
| jv-hard-001 | feature | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 0 | 75 | 24.21 | 6435 | failed | - |
| jv-hard-002 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 89 | 28.20 | 6043 | passed | passed |

## 失败记录

- `py-feat-002`: tests_failed_single
- `jv-test-001`: tests_failed_single
- `py-hard-003`: tests_failed_single
- `jv-hard-001`: tests_failed_single

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `1832f3e8-08bd-4571-825a-3b06b5171765` |
| `examples/sample-python` | `e1429107-8073-4ff5-ac42-e628efca2483` |

## Agent Run ID

- `py-bug-001`: `477a6e01-0544-4ea1-af09-25b6cf9635e6`
- `py-bug-002`: `8bbb61dc-bf30-4c45-b737-0cef750a2459`
- `py-feat-001`: `bd7fb9ed-77f7-428f-9e8d-c38da2a86fe6`
- `py-feat-002`: `bc6ebdd2-5c49-4a2e-8538-74e5abfaf62c`
- `py-ref-001`: `a02562be-b942-4a26-b5e2-3d295ac3b23e`
- `py-test-001`: `3f2d03f9-d54d-4eb0-a680-b520e25d1ef5`
- `jv-bug-001`: `42e77879-d807-46c3-a95a-8e829f9ddb09`
- `jv-bug-002`: `fab749b3-cae4-4d5f-844b-071cdddc7d6e`
- `jv-feat-001`: `091d04b8-8fd3-47fa-bf11-3b7433320fd2`
- `jv-ref-001`: `27cdd609-ff88-4910-ae5c-b6874da43cb2`
- `jv-test-001`: `3250b0fc-29ff-4293-8d70-e6b2612c53fc`
- `py-hard-001`: `f0962f5b-e703-4472-928f-78f1e1ba209b`
- `py-hard-002`: `b3cf85a0-e732-42e6-9af7-2db0c0b41259`
- `py-hard-003`: `314d465f-cc96-4d21-a1cb-90ce74eb09cf`
- `jv-hard-001`: `e9e4d175-fff5-4f63-b21d-a59329b78f8d`
- `jv-hard-002`: `fd400f97-2b45-4ec8-a299-6329db0bfdaa`
