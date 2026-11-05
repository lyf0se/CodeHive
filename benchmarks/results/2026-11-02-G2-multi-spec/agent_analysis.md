# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-11-02-G2-multi-spec` |
| arm | `G2` |
| agent_mode | `multi` |
| reviewer | `on` |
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
| 完成数 | 12 |
| 成功率（测试通过 + 已落盘） | 0.7500 |
| 平均返工轮数 | 0.75 |
| tokens 总数 | 366089 |
| 平均耗时 (s) | 39.63 |
| 平均人工介入 | 2.50 |
| 平均 diff 行数 | 47.06 |
| 落盘后测试通过率 | 0.7500 |
| Reviewer 驳回次数 | 10 |
| 测试失败次数 | 11 |
| Reviewer 振荡任务数 | 4 |
| 工具调用总数 | 0 |
| 委派总数 | 0 |
| 预算耗尽任务数 | 0 |
| 平均引用数 | 8.00 |
| 平均步骤数 | 7.25 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-bug-001 | bugfix | failed | 0 | 0 | 2 | 2 | 1 | 0 | 0 | 0 | reviewer+tests | 1 | 60 | 36.50 | 34683 | patch_failed | - |
| py-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 23 | 30.52 | 11079 | passed | passed |
| py-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 59 | 28.51 | 12978 | passed | passed |
| py-feat-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 47 | 26.57 | 12111 | passed | passed |
| py-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 20 | 22.50 | 11912 | passed | passed |
| py-test-001 | test | completed | 1 | 1 | 2 | 1 | 2 | 0 | 0 | 0 | both+tests | 4 | 24 | 42.69 | 34316 | passed | passed |
| jv-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 29 | 28.58 | 12870 | passed | passed |
| jv-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 34 | 32.57 | 13905 | passed | passed |
| jv-feat-001 | feature | completed | 1 | 1 | 1 | 1 | 1 | 0 | 0 | 0 | both | 4 | 42 | 40.61 | 26030 | passed | passed |
| jv-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 21 | 28.57 | 14359 | passed | passed |
| jv-test-001 | test | completed | 1 | 1 | 1 | 1 | 1 | 0 | 0 | 0 | both | 4 | 28 | 40.66 | 28431 | passed | passed |
| py-hard-001 | feature | failed | 0 | 0 | 2 | 1 | 2 | 0 | 0 | 0 | both+tests | 3 | 117 | 72.90 | 45652 | passed | - |
| py-hard-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 58 | 26.57 | 12593 | passed | passed |
| py-hard-003 | feature | failed | 0 | 0 | 2 | 2 | 3 | 0 | 0 | 0 | both+tests | 1 | 45 | 54.60 | 33099 | patch_failed | - |
| jv-hard-001 | feature | completed | 1 | 1 | 1 | 1 | 1 | 0 | 0 | 0 | both | 4 | 10 | 46.73 | 28352 | passed | passed |
| jv-hard-002 | refactor | failed | 0 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | reviewer | 3 | 136 | 74.96 | 33719 | passed | - |

## 失败记录

- `py-bug-001`: review_or_tests_not_passed
- `py-hard-001`: apply_failed: app/discount.py: context mismatch near line 43
- `py-hard-003`: review_or_tests_not_passed
- `jv-hard-002`: apply_failed: src/main/java/com/codehive/sample/order/Order.java: context mismatch near line 56

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `8ac51bb1-5594-4e47-84b2-c061400abd7f` |
| `examples/sample-python` | `63cd56e5-9a7f-4b3a-9c04-f2d15f9ec2d7` |

## Agent Run ID

- `py-bug-001`: `86ef3189-26e3-4053-b631-811ab68a8319`
- `py-bug-002`: `ff888b1f-f79e-48e0-ba61-02e54a3a19b4`
- `py-feat-001`: `b623ca59-bd46-443c-a148-64fe7356199b`
- `py-feat-002`: `a2cd57d0-62cb-414f-a210-20d6be7cef40`
- `py-ref-001`: `870cbb90-8ef2-4c57-a762-6994e55a76b4`
- `py-test-001`: `72a38755-1c15-4e57-9082-94be01423f49`
- `jv-bug-001`: `89fc5fdc-f596-4f43-b809-35b4c3b2a55a`
- `jv-bug-002`: `6e3b3511-777c-41dc-9643-aef2a3ccb4cd`
- `jv-feat-001`: `49534ef1-4f7b-4b47-b7af-736fee4a1047`
- `jv-ref-001`: `54d1b249-ae9a-4dd1-af00-055117a5af7e`
- `jv-test-001`: `ecb9d3ba-d370-4e72-a551-4363e92817f8`
- `py-hard-001`: `0cbbfaaa-9220-4532-afb5-f243633832e9`
- `py-hard-002`: `76d46ba6-a690-49dd-9543-5270f7726597`
- `py-hard-003`: `961cd0ef-3521-43d0-837a-e53b47cda5b9`
- `jv-hard-001`: `0cb1196c-ebfe-470f-b267-4309ccb34c04`
- `jv-hard-002`: `1c5f8328-4ba9-404f-a3cd-6e4b00b238b8`
