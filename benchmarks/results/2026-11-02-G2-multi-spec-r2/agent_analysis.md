# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-11-02-G2-multi-spec-r2` |
| arm | `G2` |
| agent_mode | `multi` |
| reviewer | `on` |
| spec | `on` |
| approve | `auto` |
| workspace | `examples/sample-java+examples/sample-python` |
| tasks | `agent_tasks.json` (v0.4) |
| 对话模型 | `qwen/qwen3.8-flash` |
| 角色模型 | `{}` |
| 向量模型 | `qwen-dashscope/text-embedding-v4` |
| prompt_version | `orchestrator-inline-v0.1` |

## 汇总

| 指标 | 值 |
|---|---:|
| 任务数 | 16 |
| 完成数 | 11 |
| 成功率（测试通过 + 已落盘） | 0.6875 |
| 平均返工轮数 | 0.81 |
| tokens 总数 | 374071 |
| 平均耗时 (s) | 35.90 |
| 平均人工介入 | 1.69 |
| 平均 diff 行数 | 48.88 |
| 落盘后测试通过率 | 0.6875 |
| Reviewer 驳回次数 | 14 |
| 测试失败次数 | 10 |
| Reviewer 振荡任务数 | 2 |
| 工具调用总数 | 0 |
| 委派总数 | 0 |
| 预算耗尽任务数 | 0 |
| 平均引用数 | 8.00 |
| 平均步骤数 | 7.44 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-bug-001 | bugfix | failed | 0 | 0 | 2 | 2 | 1 | 0 | 0 | 0 | reviewer+tests | 1 | 28 | 36.67 | 33377 | passed | - |
| py-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 24 | 24.44 | 10654 | passed | passed |
| py-feat-001 | feature | completed | 1 | 1 | 1 | 1 | 1 | 0 | 0 | 0 | both | 2 | 41 | 34.71 | 23093 | passed | passed |
| py-feat-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 29 | 26.51 | 11976 | passed | passed |
| py-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 17 | 22.48 | 12176 | passed | passed |
| py-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 24 | 18.49 | 11033 | passed | passed |
| jv-bug-001 | bugfix | failed | 0 | 0 | 2 | 2 | 1 | 0 | 0 | 0 | reviewer+tests | 1 | 30 | 40.64 | 37081 | patch_failed | - |
| jv-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 35 | 26.63 | 13918 | passed | passed |
| jv-feat-001 | feature | completed | 1 | 1 | 1 | 1 | 0 | 0 | 0 | 0 | reviewer | 2 | 87 | 48.78 | 28568 | passed | passed |
| jv-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 21 | 24.50 | 14057 | passed | passed |
| jv-test-001 | test | completed | 1 | 1 | 1 | 0 | 1 | 0 | 0 | 0 | tests | 2 | 30 | 38.61 | 28091 | passed | passed |
| py-hard-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 126 | 30.53 | 15831 | passed | passed |
| py-hard-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 56 | 24.50 | 12833 | passed | passed |
| py-hard-003 | feature | failed | 0 | 0 | 2 | 2 | 3 | 0 | 0 | 0 | both+tests | 1 | 91 | 48.81 | 35757 | patch_failed | - |
| jv-hard-001 | feature | failed | 0 | 0 | 2 | 3 | 3 | 0 | 0 | 0 | both | 1 | 104 | 60.77 | 41299 | patch_failed | - |
| jv-hard-002 | refactor | failed | 0 | 0 | 2 | 3 | 0 | 0 | 0 | 0 | reviewer | 1 | 39 | 67.33 | 44327 | passed | - |

## 失败记录

- `py-bug-001`: review_or_tests_not_passed
- `jv-bug-001`: review_or_tests_not_passed
- `py-hard-003`: review_or_tests_not_passed
- `jv-hard-001`: review_or_tests_not_passed
- `jv-hard-002`: review_or_tests_not_passed

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `8ac51bb1-5594-4e47-84b2-c061400abd7f` |
| `examples/sample-python` | `63cd56e5-9a7f-4b3a-9c04-f2d15f9ec2d7` |

## Agent Run ID

- `py-bug-001`: `9455851f-cdb4-48cb-83d2-9f6fd4f2886f`
- `py-bug-002`: `503c2597-df79-4c3e-a60a-2c79ba310684`
- `py-feat-001`: `7c2211bb-1dd3-4cad-8fc3-4c0bf68fb28d`
- `py-feat-002`: `efc0c264-60de-48b2-966b-7b54a7d47ee5`
- `py-ref-001`: `11a1c147-9e06-4471-8413-12febfb60d78`
- `py-test-001`: `b91762b1-803e-4110-8829-528959137f2c`
- `jv-bug-001`: `b5f7001a-c261-4263-aacc-fd1a1efef13e`
- `jv-bug-002`: `cc290901-e5b7-4a3a-9b2c-e2445524a051`
- `jv-feat-001`: `c290c419-5d6a-497a-b2c8-7a140127cb7d`
- `jv-ref-001`: `238a3db8-86d3-49d3-b0e1-9bd2a6037617`
- `jv-test-001`: `b816df56-3bce-4623-8319-fba857c98c3b`
- `py-hard-001`: `e83c98d0-5334-4de6-9e8d-a27f2491e12b`
- `py-hard-002`: `7f6bcc73-9207-43f0-9361-1de0f58288d3`
- `py-hard-003`: `ee898155-d53a-43db-be20-51698d1680ff`
- `jv-hard-001`: `bff7ecf9-81bf-4173-94a5-193134740b6d`
- `jv-hard-002`: `9d02f8fc-5f9d-4d9b-9abf-309a6254d1c9`
