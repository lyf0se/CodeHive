# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-10-29-E-multi-v03` |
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
| 完成数 | 9 |
| 成功率（测试通过 + 已落盘） | 0.8182 |
| 平均返工轮数 | 0.64 |
| tokens 总数 | 107311 |
| 平均耗时 (s) | 37.96 |
| 平均人工介入 | 1.82 |
| 平均 diff 行数 | 28.64 |
| 落盘后测试通过率 | 0.8182 |
| 平均引用数 | 8.00 |
| 平均步骤数 | 6.91 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---|---|
| py-bug-001 | bugfix | completed | 1 | 1 | 0 | 2 | 30 | 22.34 | 5399 | passed | passed |
| py-bug-002 | bugfix | completed | 1 | 1 | 1 | 2 | 27 | 40.53 | 10427 | passed | passed |
| py-feat-001 | feature | completed | 1 | 1 | 1 | 2 | 33 | 40.59 | 11158 | passed | passed |
| py-feat-002 | feature | failed | 0 | 0 | 2 | 1 | 77 | 70.91 | 18305 | patch_failed | - |
| py-ref-001 | refactor | completed | 1 | 1 | 0 | 2 | 19 | 24.32 | 5654 | passed | passed |
| py-test-001 | test | completed | 1 | 1 | 0 | 2 | 26 | 28.32 | 5579 | passed | passed |
| jv-bug-001 | bugfix | completed | 1 | 1 | 0 | 2 | 30 | 30.54 | 5660 | passed | passed |
| jv-bug-002 | bugfix | completed | 1 | 1 | 0 | 2 | 12 | 26.39 | 6685 | passed | passed |
| jv-feat-001 | feature | failed | 0 | 0 | 2 | 1 | 14 | 60.67 | 20603 | passed | - |
| jv-ref-001 | refactor | completed | 1 | 1 | 0 | 2 | 26 | 26.35 | 5615 | passed | passed |
| jv-test-001 | test | completed | 1 | 1 | 1 | 2 | 21 | 46.57 | 12226 | passed | passed |

## 失败记录

- `py-feat-002`: review_or_tests_not_passed
- `jv-feat-001`: review_or_tests_not_passed

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `1832f3e8-08bd-4571-825a-3b06b5171765` |
| `examples/sample-python` | `e1429107-8073-4ff5-ac42-e628efca2483` |

## Agent Run ID

- `py-bug-001`: `5cc531bc-8eb7-431d-bbf0-0e5082296450`
- `py-bug-002`: `f8f0d85c-bf32-4a36-887c-6cedcbc5d8d8`
- `py-feat-001`: `609ddc87-60b7-4a49-a7a3-762288ea8f34`
- `py-feat-002`: `a0d47bce-e549-46af-9dc1-e53c15b38847`
- `py-ref-001`: `d20c06fb-f249-41fb-ac1d-041e4e0d4895`
- `py-test-001`: `41d6e4b2-d1c9-40c6-be59-21116ee6901c`
- `jv-bug-001`: `03a9e8f5-82e6-4bbe-9854-f82017539241`
- `jv-bug-002`: `b86fb1af-a723-4990-9546-24ea64982f57`
- `jv-feat-001`: `6c92caf7-665c-45ad-8bab-efda03bd7e33`
- `jv-ref-001`: `640f2a4d-0d11-47fd-a9d4-8903581f4ad0`
- `jv-test-001`: `665f2899-33b5-4dd0-8def-66a4fb56c5ad`
