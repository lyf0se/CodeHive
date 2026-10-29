# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-10-30-E-multi-noreview-v07a` |
| arm | `multi-noreview` |
| agent_mode | `multi` |
| reviewer | `off` |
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
| 完成数 | 15 |
| 成功率（测试通过 + 已落盘） | 0.9375 |
| 平均返工轮数 | 0.25 |
| tokens 总数 | 109634 |
| 平均耗时 (s) | 30.59 |
| 平均人工介入 | 1.94 |
| 平均 diff 行数 | 39.75 |
| 落盘后测试通过率 | 0.9375 |
| Reviewer 驳回次数 | 0 |
| 测试失败次数 | 5 |
| Reviewer 振荡任务数 | 0 |
| 工具调用总数 | 0 |
| 委派总数 | 0 |
| 预算耗尽任务数 | 0 |
| 平均引用数 | 8.00 |
| 平均步骤数 | 4.50 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 30 | 20.28 | 4754 | passed | passed |
| py-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 28 | 24.29 | 4502 | passed | passed |
| py-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 9 | 20.22 | 4733 | passed | passed |
| py-feat-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 26 | 24.27 | 4582 | passed | passed |
| py-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 26 | 24.33 | 5693 | passed | passed |
| py-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 26 | 22.25 | 4841 | passed | passed |
| jv-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 30 | 28.31 | 4471 | passed | passed |
| jv-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 12 | 26.26 | 5613 | passed | passed |
| jv-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 14 | 34.37 | 5907 | passed | passed |
| jv-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 24 | 24.36 | 4643 | passed | passed |
| jv-test-001 | test | completed | 1 | 1 | 1 | 0 | 1 | 0 | 0 | 0 | tests | 2 | 27 | 38.43 | 12126 | passed | passed |
| py-hard-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 128 | 38.35 | 6768 | passed | passed |
| py-hard-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 52 | 26.29 | 5057 | passed | passed |
| py-hard-003 | feature | failed | 0 | 0 | 2 | 0 | 3 | 0 | 0 | 0 | tests | 1 | 44 | 48.44 | 15426 | patch_failed | - |
| jv-hard-001 | feature | completed | 1 | 1 | 1 | 0 | 1 | 0 | 0 | 0 | tests | 2 | 81 | 56.52 | 14133 | passed | passed |
| jv-hard-002 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 79 | 32.44 | 6385 | passed | passed |

## 失败记录

- `py-hard-003`: review_or_tests_not_passed

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `1832f3e8-08bd-4571-825a-3b06b5171765` |
| `examples/sample-python` | `e1429107-8073-4ff5-ac42-e628efca2483` |

## Agent Run ID

- `py-bug-001`: `23dc7bf9-1735-4a0c-97c7-bacdf82dadb9`
- `py-bug-002`: `04f9b675-559c-4b22-948d-613903993f80`
- `py-feat-001`: `775da69d-619a-4d26-a9d4-75790bc2f5ef`
- `py-feat-002`: `80d1bead-10a1-46de-ad9f-5c89f64531e9`
- `py-ref-001`: `564974c5-524f-400b-aa0a-174b51c12920`
- `py-test-001`: `094dab5f-d883-4c89-a1fc-f3ec3b198896`
- `jv-bug-001`: `eb95ca05-28f1-41e3-95a1-ab1c2c4219f6`
- `jv-bug-002`: `674ba799-0f50-480d-b96f-4629b1659751`
- `jv-feat-001`: `ae26cc53-48fb-41a5-8c6a-1cf7ee6f95c7`
- `jv-ref-001`: `b83925ca-69b7-47b5-a6d8-321361acb6a7`
- `jv-test-001`: `a7f8f749-4c9b-4d0e-9f73-28abddd1a6a6`
- `py-hard-001`: `3bdb4f97-bd61-4d39-a2e0-617b515d30eb`
- `py-hard-002`: `254176b7-0bce-47eb-bf97-1e3ff55ad6b9`
- `py-hard-003`: `be3775bf-601e-4d61-a244-8bd13b0bdbec`
- `jv-hard-001`: `deb65f9b-afb9-40dc-a6b5-0c3682d59e28`
- `jv-hard-002`: `8cbeba9f-3645-4a45-b0d3-59c2e674997e`
