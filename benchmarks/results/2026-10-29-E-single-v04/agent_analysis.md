# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-10-29-E-single-v04` |
| arm | `single` |
| agent_mode | `single` |
| reviewer | `n/a` |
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
| tokens 总数 | 48896 |
| 平均耗时 (s) | 14.62 |
| 平均人工介入 | 0.91 |
| 平均 diff 行数 | 24.91 |
| 落盘后测试通过率 | 0.9091 |
| Reviewer 驳回次数 | 0 |
| 测试失败次数 | 0 |
| Reviewer 振荡任务数 | 0 |
| 平均引用数 | 8.00 |
| 平均步骤数 | 3.00 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | - | 1 | 30 | 16.27 | 4342 | passed | passed |
| py-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | - | 1 | 28 | 14.21 | 4028 | passed | passed |
| py-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | - | 1 | 9 | 8.12 | 4352 | passed | passed |
| py-feat-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | - | 1 | 26 | 14.27 | 4193 | passed | passed |
| py-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | - | 1 | 38 | 14.29 | 4893 | passed | passed |
| py-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | - | 1 | 26 | 14.31 | 4440 | passed | passed |
| jv-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | - | 1 | 30 | 18.34 | 4004 | passed | passed |
| jv-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | - | 1 | 12 | 16.23 | 5148 | passed | passed |
| jv-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | - | 1 | 14 | 16.26 | 4673 | passed | passed |
| jv-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | - | 1 | 24 | 14.28 | 3934 | passed | passed |
| jv-test-001 | test | failed | 0 | 0 | 0 | 0 | 0 | - | 0 | 37 | 14.21 | 4889 | patch_failed | - |

## 失败记录

- `jv-test-001`: tests_failed_single

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `1832f3e8-08bd-4571-825a-3b06b5171765` |
| `examples/sample-python` | `e1429107-8073-4ff5-ac42-e628efca2483` |

## Agent Run ID

- `py-bug-001`: `4436d99c-1f0e-4e6d-bed9-c0b73822e895`
- `py-bug-002`: `fa694ef2-de87-4d92-a937-01845a4632d1`
- `py-feat-001`: `50b3ec1e-0a27-4c06-b537-3b63a063ec93`
- `py-feat-002`: `70734e2e-5b92-431c-a818-0d301efc82fb`
- `py-ref-001`: `85e1cb56-6422-4669-a46b-4c968d72b77b`
- `py-test-001`: `6947de93-02e3-4463-a454-100cc67b5c6f`
- `jv-bug-001`: `0f259009-23f6-45f6-a712-403da6ce1788`
- `jv-bug-002`: `7c56be08-ff01-4eb5-84a4-b02fd1070a59`
- `jv-feat-001`: `4b2da175-f4c9-4781-aaab-2779c2221310`
- `jv-ref-001`: `a9a808f1-3c34-4c72-b67c-cb2c1fbcbc0a`
- `jv-test-001`: `fd536083-318b-446f-b3e7-2dcd240bebdf`
