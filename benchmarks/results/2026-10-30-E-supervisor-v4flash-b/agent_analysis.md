# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-10-30-E-supervisor-v4flash-b` |
| arm | `supervisor` |
| agent_mode | `supervisor` |
| reviewer | `n/a` |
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
| 成功率（测试通过 + 已落盘） | 0.8750 |
| 平均返工轮数 | 0.00 |
| tokens 总数 | 292659 |
| 平均耗时 (s) | 57.83 |
| 平均人工介入 | 0.94 |
| 平均 diff 行数 | 39.44 |
| 落盘后测试通过率 | 0.8750 |
| Reviewer 驳回次数 | 0 |
| 测试失败次数 | 0 |
| Reviewer 振荡任务数 | 0 |
| 工具调用总数 | 118 |
| 委派总数 | 24 |
| 预算耗尽任务数 | 2 |
| 平均引用数 | 10.06 |
| 平均步骤数 | 13.81 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 5 | 1 | 0 | - | 1 | 28 | 28.36 | 11565 | passed | passed |
| py-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 5 | 1 | 0 | - | 1 | 26 | 28.41 | 10972 | passed | passed |
| py-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 9 | 2 | 0 | - | 1 | 40 | 72.80 | 20439 | passed | passed |
| py-feat-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 7 | 1 | 0 | - | 1 | 24 | 38.55 | 14396 | passed | passed |
| py-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 6 | 1 | 0 | - | 1 | 19 | 50.68 | 15997 | passed | passed |
| py-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 6 | 1 | 0 | - | 1 | 22 | 38.43 | 13330 | passed | passed |
| jv-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 6 | 1 | 0 | - | 1 | 30 | 40.59 | 14854 | passed | passed |
| jv-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 6 | 1 | 0 | - | 1 | 12 | 34.47 | 11964 | passed | passed |
| jv-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 5 | 1 | 0 | - | 1 | 35 | 40.49 | 10724 | passed | passed |
| jv-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 5 | 1 | 0 | - | 1 | 22 | 34.45 | 11459 | passed | passed |
| jv-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 6 | 1 | 0 | - | 1 | 31 | 38.42 | 10666 | passed | passed |
| py-hard-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 10 | 2 | 0 | - | 1 | 95 | 89.05 | 24473 | passed | passed |
| py-hard-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 8 | 1 | 0 | - | 1 | 54 | 56.66 | 21307 | passed | passed |
| py-hard-003 | feature | completed | 1 | 1 | 0 | 0 | 0 | 10 | 2 | 0 | - | 1 | 52 | 80.86 | 23887 | passed | passed |
| jv-hard-001 | feature | failed | 0 | 0 | 0 | 0 | 0 | 12 | 4 | 1 | - | 0 | 53 | 137.54 | 37697 | failed | - |
| jv-hard-002 | refactor | completed | 1 | 0 | 0 | 0 | 0 | 12 | 3 | 1 | - | 1 | 88 | 115.48 | 38929 | passed | failed |

## 失败记录

- `jv-hard-001`: tests_failed_supervisor

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `c2e8c87d-0d1c-4821-bda6-8b96fcbabde6` |
| `examples/sample-python` | `1b168f12-1215-4461-962f-d3252a9d1172` |

## Agent Run ID

- `py-bug-001`: `7f158c9d-1f48-4ad6-86cc-5a71811113a8`
- `py-bug-002`: `73c1fa59-eabb-4b55-9186-2c4780746453`
- `py-feat-001`: `4f552819-ddc5-4eb3-a70f-c249f003fc5e`
- `py-feat-002`: `dd147f5a-da06-4cb0-8e26-84f0e106dd35`
- `py-ref-001`: `ddd3c866-9a34-4cb6-b6e8-bace46ec7d73`
- `py-test-001`: `a52dd08b-58d6-470b-9f49-7354ccbe2cf1`
- `jv-bug-001`: `ab3cb100-47ab-414d-97ba-02ce91785c1c`
- `jv-bug-002`: `ac113f29-f98e-45a9-8781-8679c2e24d70`
- `jv-feat-001`: `b211d491-3e81-4a2b-bb99-6d798added53`
- `jv-ref-001`: `0e30abc6-ed9f-4a69-b23c-14b528ca9113`
- `jv-test-001`: `193c2416-4320-48ae-95b8-f4cfd56ff180`
- `py-hard-001`: `68433ebe-a68f-4e2d-8afc-bf155444afae`
- `py-hard-002`: `d42af3eb-76c7-4deb-8f58-9804454c256e`
- `py-hard-003`: `704a8290-d4bc-4f3f-8677-acb62fc9e6df`
- `jv-hard-001`: `a97cbff6-f6c3-474b-ab93-dc4ac5dfdaf1`
- `jv-hard-002`: `e734d7e0-fbed-463d-b5be-00404e702a87`
