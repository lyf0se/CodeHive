# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-11-03-G2-spark-full` |
| arm | `G2` |
| agent_mode | `multi` |
| reviewer | `on` |
| spec | `on` |
| approve | `auto` |
| workspace | `examples/sample-java+examples/sample-python` |
| tasks | `agent_tasks.json` (v0.4) |
| 对话模型 | `xfyun/spark-x2.6` |
| 角色模型 | `{}` |
| 向量模型 | `qwen-dashscope/text-embedding-v4` |
| prompt_version | `orchestrator-inline-v0.1` |

## 汇总

| 指标 | 值 |
|---|---:|
| 任务数 | 16 |
| 完成数 | 16 |
| 成功率（测试通过 + 已落盘） | 1.0000 |
| 平均返工轮数 | 0.44 |
| tokens 总数 | 375238 |
| 平均耗时 (s) | 87.29 |
| 平均人工介入 | 2.00 |
| 平均 diff 行数 | 59.75 |
| 落盘后测试通过率 | 1.0000 |
| Reviewer 驳回次数 | 6 |
| 测试失败次数 | 6 |
| Reviewer 振荡任务数 | 1 |
| 工具调用总数 | 0 |
| 委派总数 | 0 |
| 预算耗尽任务数 | 0 |
| 平均引用数 | 8.00 |
| 平均步骤数 | 6.31 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-bug-001 | bugfix | completed | 1 | 1 | 1 | 1 | 1 | 0 | 0 | 0 | both | 2 | 86 | 129.48 | 31229 | passed | passed |
| py-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 35 | 60.90 | 13620 | passed | passed |
| py-feat-001 | feature | completed | 1 | 1 | 1 | 1 | 1 | 0 | 0 | 0 | both | 2 | 29 | 99.36 | 30448 | passed | passed |
| py-feat-002 | feature | completed | 1 | 1 | 1 | 1 | 0 | 0 | 0 | 0 | reviewer | 2 | 58 | 93.79 | 29757 | passed | passed |
| py-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 30 | 48.78 | 17214 | passed | passed |
| py-test-001 | test | completed | 1 | 1 | 1 | 1 | 1 | 0 | 0 | 0 | both | 2 | 20 | 91.20 | 30154 | passed | passed |
| jv-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 33 | 60.68 | 18030 | passed | passed |
| jv-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 42 | 70.90 | 18173 | passed | passed |
| jv-feat-001 | feature | completed | 1 | 1 | 1 | 1 | 1 | 0 | 0 | 0 | both | 2 | 76 | 113.48 | 39240 | passed | passed |
| jv-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 24 | 72.92 | 15841 | passed | passed |
| jv-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 46 | 91.16 | 18281 | passed | passed |
| py-hard-001 | feature | completed | 1 | 1 | 1 | 0 | 1 | 0 | 0 | 0 | tests | 2 | 25 | 75.12 | 20397 | passed | passed |
| py-hard-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 64 | 85.12 | 13819 | passed | passed |
| py-hard-003 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 121 | 75.03 | 17958 | passed | passed |
| jv-hard-001 | feature | completed | 1 | 1 | 1 | 1 | 1 | 0 | 0 | 0 | both | 2 | 150 | 139.68 | 41128 | passed | passed |
| jv-hard-002 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 117 | 88.99 | 19949 | passed | passed |

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `3cf4176e-a1b3-40a2-bb33-279dbdac3b28` |
| `examples/sample-python` | `10f87293-29e9-4bae-a8a0-065d56979d6f` |

## Agent Run ID

- `py-bug-001`: `296e6260-181c-4c22-b9b2-90ce7fc4b2e4`
- `py-bug-002`: `065be51d-a27f-4d5c-b31b-63ed1fdfd23a`
- `py-feat-001`: `f512584f-afa4-49a6-8717-17b55326c6a9`
- `py-feat-002`: `17c814c2-5f8b-4660-8850-5f874f590d82`
- `py-ref-001`: `d9a8d024-073c-4756-be54-b05b1de033ac`
- `py-test-001`: `ed11fd7e-0bd8-43b9-81f1-bb0ec04767eb`
- `jv-bug-001`: `af8da847-5856-47af-84cb-2bdaa68c3c82`
- `jv-bug-002`: `a08d63f6-346e-4fef-83f0-bf465a220fd4`
- `jv-feat-001`: `bd3ed4f9-052c-4d56-a48e-fdb791f18c44`
- `jv-ref-001`: `9029bdb9-0f6f-417a-82b6-7f9c2d34d29a`
- `jv-test-001`: `ff8b4efb-4655-450b-a372-d2b6d8146e8b`
- `py-hard-001`: `97436ce4-f1a5-4041-afc8-8664704eb533`
- `py-hard-002`: `0b5de59f-7562-46b8-aeac-cdd091a9dfa5`
- `py-hard-003`: `34c3e613-26c3-459e-870a-56a5db5a8542`
- `jv-hard-001`: `4c783c8f-89d6-44a9-bd75-c9117afd43b0`
- `jv-hard-002`: `e6e34bbf-16bd-46b6-b396-b73170dda504`
