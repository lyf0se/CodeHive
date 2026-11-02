# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-11-02-G1-multi-noreview-spec` |
| arm | `G1` |
| agent_mode | `multi` |
| reviewer | `off` |
| spec | `on` |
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
| 完成数 | 15 |
| 成功率（测试通过 + 已落盘） | 0.9375 |
| 平均返工轮数 | 0.31 |
| tokens 总数 | 143646 |
| 平均耗时 (s) | 28.93 |
| 平均人工介入 | 1.94 |
| 平均 diff 行数 | 42.38 |
| 落盘后测试通过率 | 0.9375 |
| Reviewer 驳回次数 | 0 |
| 测试失败次数 | 6 |
| Reviewer 振荡任务数 | 0 |
| 工具调用总数 | 0 |
| 委派总数 | 0 |
| 预算耗尽任务数 | 0 |
| 平均引用数 | 8.00 |
| 平均步骤数 | 4.62 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 28 | 22.59 | 6418 | passed | passed |
| py-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 30 | 16.44 | 5773 | passed | passed |
| py-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 46 | 24.60 | 6645 | passed | passed |
| py-feat-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 46 | 26.52 | 6425 | passed | passed |
| py-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 20 | 20.49 | 6775 | passed | passed |
| py-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 22 | 22.51 | 6312 | passed | passed |
| jv-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 30 | 30.58 | 7039 | passed | passed |
| jv-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 12 | 28.55 | 7451 | passed | passed |
| jv-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 56 | 28.54 | 7297 | passed | passed |
| jv-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 27 | 26.60 | 7663 | passed | passed |
| jv-test-001 | test | completed | 1 | 1 | 1 | 0 | 1 | 0 | 0 | 0 | tests | 2 | 24 | 30.53 | 13784 | passed | passed |
| py-hard-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 127 | 36.57 | 9122 | passed | passed |
| py-hard-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 56 | 22.60 | 6996 | passed | passed |
| py-hard-003 | feature | failed | 0 | 0 | 2 | 0 | 3 | 0 | 0 | 0 | tests | 1 | 60 | 42.52 | 17047 | patch_failed | - |
| jv-hard-001 | feature | completed | 1 | 1 | 2 | 0 | 2 | 0 | 0 | 0 | tests | 2 | 63 | 54.69 | 20965 | passed | passed |
| jv-hard-002 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 31 | 28.51 | 7934 | passed | passed |

## 失败记录

- `py-hard-003`: review_or_tests_not_passed

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `8ac51bb1-5594-4e47-84b2-c061400abd7f` |
| `examples/sample-python` | `63cd56e5-9a7f-4b3a-9c04-f2d15f9ec2d7` |

## Agent Run ID

- `py-bug-001`: `d6ea795a-dbea-4fa6-ae6f-6afc28511550`
- `py-bug-002`: `ed194b5e-6d61-4c75-884e-7dacf430d9e0`
- `py-feat-001`: `b1c291a6-4343-4872-b720-33607776a445`
- `py-feat-002`: `181cde64-6e17-4bcb-a443-5c17723ea170`
- `py-ref-001`: `b03a9bd6-b959-4dd1-816f-72050fc76d55`
- `py-test-001`: `54446824-8ecf-4351-ba9a-237aaea16614`
- `jv-bug-001`: `c1c3c7a3-c494-4827-8cc7-fe50b88b1242`
- `jv-bug-002`: `25a2d90b-bde5-41b7-bc8c-7798319b986a`
- `jv-feat-001`: `ca531e69-726c-4b75-86c0-f8a6380707cb`
- `jv-ref-001`: `bd8f0d3b-f6fc-45d4-9528-070e1553740c`
- `jv-test-001`: `558a7374-9840-462e-9cc3-cdd4746c1064`
- `py-hard-001`: `054d25e7-b2b9-484a-8cee-48e14338e582`
- `py-hard-002`: `c0a2bf22-0876-4370-b735-fe712cc989ed`
- `py-hard-003`: `206cbddd-4514-48e8-8005-d346c2a2cf58`
- `jv-hard-001`: `9924f214-4c1b-4d86-856b-6d34f63677f8`
- `jv-hard-002`: `3001de08-0d87-487a-ac89-23bd219d4cd9`
