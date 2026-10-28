# 实验 E · 端到端分析任务

| 配置 | 值 |
|---|---|
| run_label | `2026-10-28-E-multi-v02b` |
| agent_mode | `multi` |
| workspace | `CodeHive+examples/sample-java+examples/sample-python` |
| tasks | `agent_tasks.json` (v0.2) |
| 对话模型 | `qwen/qwen3.7-plus` |
| 向量模型 | `qwen/qwen3.7-text-embedding` |
| prompt_version | `orchestrator-inline-v0.1` |

## 汇总

| 指标 | 值 |
|---|---:|
| 任务数 | 10 |
| 完成数 | 10 |
| 成功率 | 1.0000 |
| 平均耗时 (s) | 28.53 |
| tokens 总数 | 29670 |
| 平均引用数 | 8.00 |
| 平均步骤数 | 4.00 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 模式 | 任务 | 状态 | 耗时 (s) | tokens | 引用数 | 步骤 | 评审 |
|---|---|---|---|---:|---:|---:|---:|---|
| ag-py-001 | multi | 分析 OrderService.create_order 的库存预留与订单持久化流程，指出失败时的补偿缺口，并给出关键代码位置。 | completed | 28.27 | 2405 | 8 | 4 | pass |
| ag-py-002 | multi | 分析 OrderService.cancel_order 的状态校验逻辑：哪些状态不能取消？订单不存在时会发生什么？请给出代码位置。 | completed | 28.38 | 2491 | 8 | 4 | revise |
| ag-py-003 | multi | 分析 best_discount 与 BulkDiscount、PercentageDiscount 的协作方式，说明系统如何选出最优惠折扣。 | completed | 24.25 | 2284 | 8 | 4 | pass |
| ag-py-004 | multi | 订单仓储的 next_id 为什么在并发下不安全？如果要修复，应该改哪些代码？请给出文件与行号。 | completed | 26.24 | 2444 | 8 | 4 | revise |
| ag-jv-001 | multi | 分析 OrderService.createOrder 的库存预留与订单落库流程，指出失败时的补偿缺口，并给出关键代码位置。 | completed | 22.32 | 2578 | 8 | 4 | pass |
| ag-jv-002 | multi | 订单取消时如何校验状态？已发货订单和不存在订单分别会怎样？给出实现位置。 | completed | 30.32 | 2911 | 8 | 4 | revise |
| ag-jv-003 | multi | BulkDiscount 与 PercentageDiscount 的折扣选择逻辑是什么？bestDiscount 如何选出最优策略？ | completed | 34.47 | 2974 | 8 | 4 | revise |
| ag-jv-004 | multi | OrderRepository.nextId 的并发缺陷是什么？在 Java 版本里应该怎么修复？ | completed | 22.32 | 2433 | 8 | 4 | pass |
| ag-ch-001 | multi | 混合检索的 RRF 融合在哪个文件实现？常数 k 是多少？请解释每个分支的权重来源。 | completed | 34.26 | 5606 | 8 | 4 | revise |
| ag-ch-002 | multi | 一次索引任务失败时，系统如何保证旧快照仍然可用？请指出关键函数和赋值位置。 | completed | 34.44 | 3544 | 8 | 4 | revise |

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `agent_develop/CodeHive` | `c424eb42-01a4-4153-a503-f17cefeb53d4` |
| `examples/sample-java` | `1832f3e8-08bd-4571-825a-3b06b5171765` |
| `examples/sample-python` | `e1429107-8073-4ff5-ac42-e628efca2483` |

## Agent Run ID

- `ag-py-001`: `8bd6f74a-7251-401b-84e3-49ea268134f9`
- `ag-py-002`: `65e26190-9139-46dd-9497-9921a26e32f2`
- `ag-py-003`: `ebe95849-c90a-4d30-8283-6f6b3d816ad8`
- `ag-py-004`: `0b37766d-fb8a-4776-ae56-15d55df073bf`
- `ag-jv-001`: `e1f90d09-1c62-429b-b17b-9fbebd1e0ccf`
- `ag-jv-002`: `3fce5885-4219-4425-8e18-259876bd1dc3`
- `ag-jv-003`: `36bc79ad-4d60-4ddf-be19-c0d9ee9eff72`
- `ag-jv-004`: `4ec676f3-47f1-4ae8-afe3-525eb1bee3bd`
- `ag-ch-001`: `385865b5-8221-40cf-9d84-8dad49b82ca2`
- `ag-ch-002`: `ee751ff7-32d4-47a4-ab3d-954f51e2ef3a`
