# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-10-30-E-multi-noreview-v4flash-b` |
| arm | `multi-noreview` |
| agent_mode | `multi` |
| reviewer | `off` |
| approve | `auto` |
| workspace | `examples/sample-java+examples/sample-python` |
| tasks | `agent_tasks.json` (v0.4) |
| 对话模型 | `qwen/qwen3.8-flash` |
| 向量模型 | `qwen-dashscope/text-embedding-v4` |
| prompt_version | `orchestrator-inline-v0.1` |

## 汇总

| 指标 | 值 |
|---|---:|
| 任务数 | 16 |
| 完成数 | 14 |
| 成功率（测试通过 + 已落盘） | 0.8750 |
| 平均返工轮数 | 0.38 |
| tokens 总数 | 115271 |
| 平均耗时 (s) | 32.89 |
| 平均人工介入 | 1.94 |
| 平均 diff 行数 | 35.12 |
| 落盘后测试通过率 | 0.8750 |
| Reviewer 驳回次数 | 0 |
| 测试失败次数 | 8 |
| Reviewer 振荡任务数 | 0 |
| 工具调用总数 | 0 |
| 委派总数 | 0 |
| 预算耗尽任务数 | 0 |
| 平均引用数 | 8.00 |
| 平均步骤数 | 4.75 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 28 | 20.35 | 4872 | passed | passed |
| py-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 29 | 18.35 | 4495 | passed | passed |
| py-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 33 | 20.40 | 5168 | passed | passed |
| py-feat-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 26 | 18.35 | 4882 | passed | passed |
| py-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 31 | 22.34 | 5822 | passed | passed |
| py-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 25 | 16.40 | 4708 | passed | passed |
| jv-bug-001 | bugfix | completed | 1 | 1 | 1 | 0 | 1 | 0 | 0 | 0 | tests | 2 | 33 | 32.47 | 12158 | passed | passed |
| jv-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 12 | 20.40 | 5545 | passed | passed |
| jv-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 14 | 18.36 | 6065 | passed | passed |
| jv-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 27 | 22.40 | 4529 | passed | passed |
| jv-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 27 | 20.41 | 5130 | passed | passed |
| py-hard-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 63 | 151.65 | 3628 | passed | passed |
| py-hard-002 | feature | failed | 0 | 0 | 2 | 0 | 3 | 0 | 0 | 0 | tests | 1 | 49 | 44.55 | 13863 | patch_failed | - |
| py-hard-003 | feature | failed | 0 | 0 | 2 | 0 | 3 | 0 | 0 | 0 | tests | 1 | 50 | 34.62 | 14436 | patch_failed | - |
| jv-hard-001 | feature | completed | 1 | 1 | 1 | 0 | 1 | 0 | 0 | 0 | tests | 2 | 82 | 42.72 | 14099 | passed | passed |
| jv-hard-002 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 3 | 33 | 22.54 | 5871 | passed | passed |

## 失败记录

- `py-hard-002`: review_or_tests_not_passed
- `py-hard-003`: review_or_tests_not_passed

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `c2e8c87d-0d1c-4821-bda6-8b96fcbabde6` |
| `examples/sample-python` | `1b168f12-1215-4461-962f-d3252a9d1172` |

## Agent Run ID

- `py-bug-001`: `1d0e2906-0317-407e-8343-f2fe4a42a73c`
- `py-bug-002`: `989ec7e9-25aa-4ae1-b9a5-8403de6f0162`
- `py-feat-001`: `6b74bdea-84bc-4d2c-93a7-07a7b993dd4c`
- `py-feat-002`: `ca51fb17-e4b2-49ce-a22c-657ae2e8d50c`
- `py-ref-001`: `97136362-e177-45b7-81e1-170fc4b7eb17`
- `py-test-001`: `7808d823-bea2-417b-b2f9-5233d98d4550`
- `jv-bug-001`: `c3e3395b-decf-40c3-95a6-d1698febe4f1`
- `jv-bug-002`: `ce1ea2ce-5166-4762-b93d-7d2e7c235132`
- `jv-feat-001`: `e46a8185-5b2f-4514-953e-bb0ad8e0d1f3`
- `jv-ref-001`: `5af3a7ec-5716-4426-97d3-ba492fd7d2bd`
- `jv-test-001`: `b3763e24-5fe1-4cea-972e-438f0503e3c5`
- `py-hard-001`: `ec67f326-1de7-4457-82a1-ba95cf9b94fd`
- `py-hard-002`: `f229ccc2-5de2-4c48-8a72-8c73f1df068b`
- `py-hard-003`: `941ab656-2000-4acc-9030-b9cde653e9aa`
- `jv-hard-001`: `83d0e542-e68b-4914-84e4-76771926d4c1`
- `jv-hard-002`: `a515de6f-e582-47ff-a452-3ccb50e625a3`
