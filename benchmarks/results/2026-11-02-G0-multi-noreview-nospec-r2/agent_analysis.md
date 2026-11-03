# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-11-02-G0-multi-noreview-nospec-r2` |
| arm | `G0` |
| agent_mode | `multi` |
| reviewer | `off` |
| spec | `off` |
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
| 完成数 | 13 |
| 成功率（测试通过 + 已落盘） | 0.8125 |
| 平均返工轮数 | 0.44 |
| tokens 总数 | 121741 |
| 平均耗时 (s) | 15.64 |
| 平均人工介入 | 1.81 |
| 平均 diff 行数 | 36.56 |
| 落盘后测试通过率 | 0.8125 |
| Reviewer 驳回次数 | 0 |
| 测试失败次数 | 10 |
| Reviewer 振荡任务数 | 0 |
| 工具调用总数 | 0 |
| 委派总数 | 0 |
| 预算耗尽任务数 | 0 |
| 平均引用数 | 8.00 |
| 平均步骤数 | 4.88 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 29 | 12.52 | 4733 | passed | passed |
| py-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 23 | 12.34 | 4339 | passed | passed |
| py-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 15 | 10.40 | 4809 | passed | passed |
| py-feat-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 27 | 10.33 | 4599 | passed | passed |
| py-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 19 | 8.39 | 5068 | passed | passed |
| py-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 22 | 8.26 | 4658 | passed | passed |
| jv-bug-001 | bugfix | failed | 0 | 0 | 2 | 0 | 3 | 0 | 0 | 0 | tests | 1 | 29 | 16.32 | 15194 | patch_failed | - |
| jv-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 12 | 14.33 | 5571 | passed | passed |
| jv-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 14 | 14.44 | 5218 | passed | passed |
| jv-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 26 | 14.42 | 5973 | passed | passed |
| jv-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 28 | 18.42 | 6045 | passed | passed |
| py-hard-001 | feature | completed | 1 | 1 | 1 | 0 | 1 | 0 | 0 | 0 | tests | 2 | 130 | 32.56 | 13683 | passed | passed |
| py-hard-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 58 | 14.34 | 5194 | passed | passed |
| py-hard-003 | feature | failed | 0 | 0 | 2 | 0 | 3 | 0 | 0 | 0 | tests | 1 | 53 | 22.36 | 13729 | patch_failed | - |
| jv-hard-001 | feature | failed | 0 | 0 | 2 | 0 | 3 | 0 | 0 | 0 | tests | 1 | 69 | 28.39 | 17058 | patch_failed | - |
| jv-hard-002 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 31 | 12.45 | 5870 | passed | passed |

## 失败记录

- `jv-bug-001`: review_or_tests_not_passed
- `py-hard-003`: review_or_tests_not_passed
- `jv-hard-001`: review_or_tests_not_passed

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `8ac51bb1-5594-4e47-84b2-c061400abd7f` |
| `examples/sample-python` | `63cd56e5-9a7f-4b3a-9c04-f2d15f9ec2d7` |

## Agent Run ID

- `py-bug-001`: `d2cd6e01-5fa6-4ffe-834a-c9a70f2b6ddd`
- `py-bug-002`: `ed8de035-d254-45ec-9888-9663851c39e5`
- `py-feat-001`: `4da45a4a-27f9-45e3-9a69-44bc3788e523`
- `py-feat-002`: `b45d0d81-8649-4bb5-bb93-9e3ef189ed51`
- `py-ref-001`: `707fdafa-c6dd-4800-96b1-05f424b72c8c`
- `py-test-001`: `4f9fa957-1e93-4fc8-81d0-d4021a33263f`
- `jv-bug-001`: `1c3528d0-6651-4aba-83ce-d5f0305f9d62`
- `jv-bug-002`: `7e2ed6ca-b054-4046-9c49-b53bcc4bb829`
- `jv-feat-001`: `ce72b3e7-fd5b-420a-86c0-69fb756887d8`
- `jv-ref-001`: `caf2cc67-975a-45be-a9d5-778c65383923`
- `jv-test-001`: `7e46d0dc-d074-44d3-a35f-c78cc53471cd`
- `py-hard-001`: `6c9ed068-0176-4b7d-9fea-24a5c8410a7f`
- `py-hard-002`: `4c4f6828-d9af-41a9-85ea-8fc4304ee37f`
- `py-hard-003`: `28f53135-cbde-445a-a308-de54cfbf115e`
- `jv-hard-001`: `91397212-2161-45d3-8f26-601f233344ff`
- `jv-hard-002`: `3bb95bdc-7d73-43f0-96d5-ac0993a66597`
