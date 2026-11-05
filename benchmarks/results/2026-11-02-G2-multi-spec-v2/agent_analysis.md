# 实验 E · 端到端研发任务

| 配置 | 值 |
|---|---|
| run_label | `2026-11-02-G2-multi-spec-v2` |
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
| 平均返工轮数 | 0.56 |
| tokens 总数 | 327974 |
| 平均耗时 (s) | 38.63 |
| 平均人工介入 | 2.25 |
| 平均 diff 行数 | 56.56 |
| 落盘后测试通过率 | 0.6875 |
| Reviewer 驳回次数 | 9 |
| 测试失败次数 | 12 |
| Reviewer 振荡任务数 | 3 |
| 工具调用总数 | 0 |
| 委派总数 | 0 |
| 预算耗尽任务数 | 0 |
| 平均引用数 | 8.00 |
| 平均步骤数 | 6.69 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|
| py-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 28 | 24.50 | 11485 | passed | passed |
| py-bug-002 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 28 | 24.47 | 10796 | passed | passed |
| py-feat-001 | feature | completed | 1 | 1 | 1 | 1 | 1 | 0 | 0 | 0 | both | 3 | 73 | 46.80 | 26368 | passed | passed |
| py-feat-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 4 | 50 | 28.61 | 12317 | passed | passed |
| py-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 19 | 22.48 | 11854 | passed | passed |
| py-test-001 | test | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 25 | 24.48 | 11537 | passed | passed |
| jv-bug-001 | bugfix | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 29 | 28.51 | 12956 | passed | passed |
| jv-bug-002 | bugfix | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 3 | 35 | 32.67 | 14214 | passed | - |
| jv-feat-001 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 57 | 34.52 | 13998 | passed | passed |
| jv-ref-001 | refactor | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 27 | 24.49 | 13838 | passed | passed |
| jv-test-001 | test | failed | 0 | 0 | 2 | 2 | 3 | 0 | 0 | 0 | both+tests | 1 | 42 | 78.77 | 35981 | patch_failed | - |
| py-hard-001 | feature | completed | 1 | 1 | 2 | 1 | 2 | 0 | 0 | 0 | both+tests | 4 | 131 | 66.74 | 46963 | passed | passed |
| py-hard-002 | feature | completed | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | - | 2 | 63 | 30.56 | 13096 | passed | passed |
| py-hard-003 | feature | failed | 0 | 0 | 2 | 3 | 3 | 0 | 0 | 0 | both | 1 | 95 | 48.76 | 34000 | patch_failed | - |
| jv-hard-001 | feature | failed | 0 | 0 | 2 | 2 | 3 | 0 | 0 | 0 | both+tests | 1 | 90 | 58.87 | 41219 | failed | - |
| jv-hard-002 | refactor | failed | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | - | 3 | 113 | 42.78 | 17352 | passed | - |

## 失败记录

- `jv-bug-002`: apply_failed: src/main/java/com/codehive/sample/order/OrderService.java: context mismatch near line 54
- `jv-test-001`: review_or_tests_not_passed
- `py-hard-003`: review_or_tests_not_passed
- `jv-hard-001`: review_or_tests_not_passed
- `jv-hard-002`: apply_failed: src/main/java/com/codehive/sample/order/Order.java: context mismatch near line 56

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-java` | `8ac51bb1-5594-4e47-84b2-c061400abd7f` |
| `examples/sample-python` | `63cd56e5-9a7f-4b3a-9c04-f2d15f9ec2d7` |

## Agent Run ID

- `py-bug-001`: `480a3385-6a6a-4b0c-a027-e77c968cd333`
- `py-bug-002`: `f1f408f4-31ee-4a7b-91d0-9c135db805d0`
- `py-feat-001`: `1ac1f37b-4a03-4f43-b373-fa13ab92e34f`
- `py-feat-002`: `fc694e04-b299-4d96-a329-97d7ae899c60`
- `py-ref-001`: `d6878fa7-0254-45b0-bb3d-9fd10cc20a49`
- `py-test-001`: `cf4f7864-0b26-4367-b1c6-0c073400c842`
- `jv-bug-001`: `3f616343-3387-456c-8057-f751e2ffce2c`
- `jv-bug-002`: `ad078b3c-d92c-456a-82a1-61a59322cc89`
- `jv-feat-001`: `139763d4-900c-4b1b-b084-8b10a5c9877f`
- `jv-ref-001`: `0272e769-2b24-4bd6-8660-87c4a289c3f1`
- `jv-test-001`: `0045a92a-e2b7-4a1f-a2f5-cb23b3a92eab`
- `py-hard-001`: `0cf35c88-d060-4476-8c68-98652b6bf69c`
- `py-hard-002`: `ee05f83a-ebf9-484f-b5cc-a6f2027ed534`
- `py-hard-003`: `df0783ae-ffe5-4661-9836-2a7a4cfccb09`
- `jv-hard-001`: `a0889b34-85e0-454f-abdb-ea976ea044a5`
- `jv-hard-002`: `5ad2d383-f950-400b-9270-905603115694`
