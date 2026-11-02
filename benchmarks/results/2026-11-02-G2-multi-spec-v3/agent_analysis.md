# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-11-02-G2-multi-spec-v3` |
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
| 完成数 | 14 |
| 成功率（测试通过 + 已落盘） | 0.8750 |
| 平均返工轮数 | 0.69 |
| tokens 总数 | 352861 |
| 平均耗时 (s) | 34.34 |
| 平均人工介入 | 1.88 |
| 平均 diff 行数 | 46.12 |
| 落盘后测试通过率 | 0.8750 |
| Reviewer 驳回次数 | 7 |
| 测试失败次数 | 10 |
| Reviewer 振荡任务数 | 3 |
| 工具调用总数 | 0 |
| 委派总数 | 0 |
| 预算耗尽任务数 | 0 |
| 平均引用数 | 8.00 |
| 平均步骤数 | 7.06 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-bug-001 | bugfix | completed | 1 | 1 | 2 | 1 | 1 | 0 | 0 | 0 | reviewer+tests | 2 | 25 | 38.70 | 32694 | passed | passed |
| py-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 28 | 22.45 | 10790 | passed | passed |
| py-feat-001 | feature | completed | 1 | 1 | 1 | 1 | 0 | 0 | 0 | 0 | reviewer | 2 | 78 | 40.60 | 25803 | passed | passed |
| py-feat-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 28 | 20.36 | 11527 | passed | passed |
| py-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 20 | 20.32 | 12054 | passed | passed |
| py-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 26 | 20.39 | 11072 | passed | passed |
| jv-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 29 | 26.56 | 13059 | passed | passed |
| jv-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 12 | 24.57 | 13530 | passed | passed |
| jv-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 50 | 30.55 | 13466 | passed | passed |
| jv-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 23 | 22.51 | 13979 | passed | passed |
| jv-test-001 | test | completed | 1 | 1 | 2 | 0 | 2 | 0 | 0 | 0 | tests | 2 | 27 | 44.66 | 42003 | passed | passed |
| py-hard-001 | feature | completed | 1 | 1 | 2 | 1 | 2 | 0 | 0 | 0 | both+tests | 2 | 124 | 58.87 | 44934 | passed | passed |
| py-hard-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 73 | 30.57 | 13541 | passed | passed |
| py-hard-003 | feature | failed | 0 | 0 | 2 | 2 | 3 | 0 | 0 | 0 | both+tests | 1 | 90 | 50.80 | 34994 | patch_failed | - |
| jv-hard-001 | feature | failed | 0 | 0 | 2 | 2 | 2 | 0 | 0 | 0 | both+reviewer+tests | 1 | 10 | 58.97 | 42901 | passed | - |
| jv-hard-002 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 95 | 38.62 | 16514 | passed | passed |

## 失败记录

- `py-hard-003`: review_or_tests_not_passed
- `jv-hard-001`: review_or_tests_not_passed

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `8ac51bb1-5594-4e47-84b2-c061400abd7f` |
| `examples/sample-python` | `63cd56e5-9a7f-4b3a-9c04-f2d15f9ec2d7` |

## Agent Run ID

- `py-bug-001`: `43e50acb-bb8f-4bed-bc6e-95d09da107c4`
- `py-bug-002`: `9e3d6d94-76c7-4371-b547-6633248754b8`
- `py-feat-001`: `df9188b4-c164-4862-8a9b-b17d1bde05fc`
- `py-feat-002`: `3c7624e8-37fb-4394-8ff1-35c91881d4be`
- `py-ref-001`: `2f26b389-2851-4c50-ad64-8759e043e4c2`
- `py-test-001`: `aa4d1ed6-6a8f-429f-a247-ae3491f6876f`
- `jv-bug-001`: `1c4bba2b-9f8b-4af0-a419-ebd77bacd345`
- `jv-bug-002`: `51f68aa4-1e4a-4464-b0a9-8ba5aceb7f65`
- `jv-feat-001`: `012307c6-b926-41d3-ad71-7d8c80a0651c`
- `jv-ref-001`: `5f29323b-e0f9-4dfa-b086-64ab13bb727b`
- `jv-test-001`: `7d666de4-2d6a-4df6-8d3c-ff6c4006d140`
- `py-hard-001`: `0f04fa02-09a5-4faa-9f99-c2ce17fc9ed2`
- `py-hard-002`: `5698644b-f396-41ed-827b-f0842807ee24`
- `py-hard-003`: `6b8ceef7-cf2e-49a0-b5de-997f027b9e2e`
- `jv-hard-001`: `f298eb45-90fd-497e-98d0-f442777c1b18`
- `jv-hard-002`: `61155757-0420-4790-8314-04dc115c6933`
