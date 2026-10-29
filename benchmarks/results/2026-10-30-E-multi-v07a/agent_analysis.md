# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-10-30-E-multi-v07a` |
| arm | `multi` |
| agent_mode | `multi` |
| reviewer | `on` |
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
| 平均返工轮数 | 0.38 |
| tokens 总数 | 148021 |
| 平均耗时 (s) | 36.39 |
| 平均人工介入 | 1.94 |
| 平均 diff 行数 | 40.38 |
| 落盘后测试通过率 | 0.9375 |
| Reviewer 驳回次数 | 5 |
| 测试失败次数 | 7 |
| Reviewer 振荡任务数 | 1 |
| 工具调用总数 | 0 |
| 委派总数 | 0 |
| 预算耗尽任务数 | 0 |
| 平均引用数 | 8.00 |
| 平均步骤数 | 6.12 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 30 | 26.35 | 5528 | passed | passed |
| py-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 28 | 26.30 | 5234 | passed | passed |
| py-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 9 | 22.25 | 5331 | passed | passed |
| py-feat-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 25 | 28.34 | 5355 | passed | passed |
| py-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 26 | 26.30 | 6505 | passed | passed |
| py-test-001 | test | completed | 1 | 1 | 2 | 1 | 2 | 0 | 0 | 0 | both+tests | 2 | 23 | 54.51 | 17687 | passed | passed |
| jv-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 30 | 34.36 | 5919 | passed | passed |
| jv-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 12 | 28.29 | 6948 | passed | passed |
| jv-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 14 | 28.32 | 7334 | passed | passed |
| jv-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 24 | 30.36 | 6107 | passed | passed |
| jv-test-001 | test | completed | 1 | 1 | 1 | 1 | 1 | 0 | 0 | 0 | both | 2 | 21 | 40.43 | 14255 | passed | passed |
| py-hard-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 125 | 40.36 | 8521 | passed | passed |
| py-hard-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 52 | 28.46 | 6138 | passed | passed |
| py-hard-003 | feature | failed | 0 | 0 | 2 | 2 | 3 | 0 | 0 | 0 | both+tests | 1 | 58 | 62.61 | 20486 | patch_failed | - |
| jv-hard-001 | feature | completed | 1 | 1 | 1 | 1 | 1 | 0 | 0 | 0 | both | 2 | 85 | 64.59 | 18254 | passed | passed |
| jv-hard-002 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 84 | 40.46 | 8419 | passed | passed |

## 失败记录

- `py-hard-003`: review_or_tests_not_passed

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `1832f3e8-08bd-4571-825a-3b06b5171765` |
| `examples/sample-python` | `e1429107-8073-4ff5-ac42-e628efca2483` |

## Agent Run ID

- `py-bug-001`: `40554eeb-8acf-44cd-a48a-4e02924b0d39`
- `py-bug-002`: `ab33f1ea-2363-47dc-b6a5-9ce07d4c1585`
- `py-feat-001`: `2c57ddd6-3f35-4fe2-b13c-bbb7505ce1e6`
- `py-feat-002`: `3ce8b4ac-a5f3-460e-ab4f-fbfdfec3c102`
- `py-ref-001`: `b4e56ce5-be2a-4dc9-b672-a28c1b1762f1`
- `py-test-001`: `54ebaad4-3669-432b-92c6-3971baca1f43`
- `jv-bug-001`: `0c0ec6ee-085b-499d-8583-e775522bd17f`
- `jv-bug-002`: `9333c6a4-325b-4c12-81fd-dbe8b5c2830e`
- `jv-feat-001`: `1fff8efc-b941-41eb-bf4b-4bbf3fc2f0e8`
- `jv-ref-001`: `c9e8f37e-3607-4c3b-8f2c-739f35d81298`
- `jv-test-001`: `fd7b1392-32ae-4bdd-b43a-91a85c9a1b7b`
- `py-hard-001`: `f3881721-25a9-495d-b316-fb9cf7e93fa1`
- `py-hard-002`: `ad750269-8175-499d-a676-b25f657dae70`
- `py-hard-003`: `0cd64dd1-b953-4519-a4a5-e1b39562cdd8`
- `jv-hard-001`: `5e9a293f-4a18-4068-8b5f-9d4de04b1e4f`
- `jv-hard-002`: `0256cd4a-5332-49b2-830b-06d4db6d85e2`
