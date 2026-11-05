# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-11-03-G0-spark-full-fixed2` |
| arm | `G0` |
| agent_mode | `multi` |
| reviewer | `off` |
| spec | `off` |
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
| 完成数 | 15 |
| 成功率（测试通过 + 已落盘） | 0.9375 |
| 平均返工轮数 | 0.12 |
| tokens 总数 | 131663 |
| 平均耗时 (s) | 51.92 |
| 平均人工介入 | 1.94 |
| 平均 diff 行数 | 50.12 |
| 落盘后测试通过率 | 0.9375 |
| Reviewer 驳回次数 | 0 |
| 测试失败次数 | 2 |
| Reviewer 振荡任务数 | 0 |
| 工具调用总数 | 0 |
| 委派总数 | 0 |
| 预算耗尽任务数 | 0 |
| 平均引用数 | 7.50 |
| 平均步骤数 | 4.19 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 63 | 34.56 | 6871 | passed | passed |
| py-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 34 | 28.50 | 6167 | passed | passed |
| py-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 11 | 24.47 | 6828 | passed | passed |
| py-feat-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 43 | 50.84 | 7245 | passed | passed |
| py-ref-001 | refactor | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 1 | 0 | 173.97 | 1911 | - | - |
| py-test-001 | test | completed | 1 | 1 | 1 | 0 | 1 | 0 | 0 | 0 | tests | 2 | 36 | 38.65 | 12111 | passed | passed |
| jv-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 38 | 32.51 | 8277 | passed | passed |
| jv-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 36 | 38.55 | 8087 | passed | passed |
| jv-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 43 | 40.68 | 8668 | passed | passed |
| jv-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 21 | 36.57 | 9265 | passed | passed |
| jv-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 30 | 32.71 | 7610 | passed | passed |
| py-hard-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 102 | 85.20 | 7058 | passed | passed |
| py-hard-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 60 | 32.74 | 7453 | passed | passed |
| py-hard-003 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 58 | 34.60 | 7951 | passed | passed |
| jv-hard-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 106 | 50.81 | 9372 | passed | passed |
| jv-hard-002 | refactor | completed | 1 | 1 | 1 | 0 | 1 | 0 | 0 | 0 | tests | 2 | 121 | 95.34 | 16789 | passed | passed |

## 失败记录

- `py-ref-001`: coder_failed: file_contents produced no changes

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `3cf4176e-a1b3-40a2-bb33-279dbdac3b28` |
| `examples/sample-python` | `10f87293-29e9-4bae-a8a0-065d56979d6f` |

## Agent Run ID

- `py-bug-001`: `65b68a54-5a65-4fe6-90e6-2d579da7ce11`
- `py-bug-002`: `a718e28a-9370-4b83-bb8f-c7ae83a08fb0`
- `py-feat-001`: `f3818ca0-f617-49a1-acd1-be523fd34828`
- `py-feat-002`: `6aeaed49-fb83-4cb6-8088-435e1624d9cb`
- `py-ref-001`: `0fc3b0f5-5aef-4dce-a5ff-fdde13d648d1`
- `py-test-001`: `0e1a064f-e67f-456e-81d0-4eebec397cc8`
- `jv-bug-001`: `1a19628f-c2b4-4ddc-bc11-7948268866ab`
- `jv-bug-002`: `fe5ff653-6b2a-4800-a539-16f803920bef`
- `jv-feat-001`: `baaa2f96-0a80-46d5-845f-d16a69dfdcc6`
- `jv-ref-001`: `f377c7e2-a543-4db6-88f8-b6d188450310`
- `jv-test-001`: `582c9da0-b336-4a02-9331-67ad1f3b01c7`
- `py-hard-001`: `1add376b-1894-4907-b057-8fae3b5143ea`
- `py-hard-002`: `95fc33ae-6ef3-49f7-b900-1deaad924f3d`
- `py-hard-003`: `c87a2d15-540c-4be9-b01e-9461578787e7`
- `jv-hard-001`: `e02cfc1c-6988-4358-a6df-8f2b9f47241b`
- `jv-hard-002`: `0f0c4142-69d9-439f-b205-83e11d413f79`
