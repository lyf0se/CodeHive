# 实验 E · 端到端分析任务

| 配置 | 值 |
|---|---|
| run_label | `2026-10-28-E-single-v02b` |
| agent_mode | `single` |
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
| 平均耗时 (s) | 12.96 |
| tokens 总数 | 17817 |
| 平均引用数 | 8.00 |
| 平均步骤数 | 2.00 |

> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。

## 逐任务

| ID | 模式 | 任务 | 状态 | 耗时 (s) | tokens | 引用数 | 步骤 | 评审 |
|---|---|---|---|---:|---:|---:|---:|---|
| ag-py-001 | single | 分析 OrderService.create_order 的库存预留与订单持久化流程，指出失败时的补偿缺口，并给出关键代码位置。 | completed | 14.12 | 1617 | 8 | 2 | - |
| ag-py-002 | single | 分析 OrderService.cancel_order 的状态校验逻辑：哪些状态不能取消？订单不存在时会发生什么？请给出代码位置。 | completed | 12.18 | 1217 | 8 | 2 | - |
| ag-py-003 | single | 分析 best_discount 与 BulkDiscount、PercentageDiscount 的协作方式，说明系统如何选出最优惠折扣。 | completed | 10.16 | 1349 | 8 | 2 | - |
| ag-py-004 | single | 订单仓储的 next_id 为什么在并发下不安全？如果要修复，应该改哪些代码？请给出文件与行号。 | completed | 12.18 | 1333 | 8 | 2 | - |
| ag-jv-001 | single | 分析 OrderService.createOrder 的库存预留与订单落库流程，指出失败时的补偿缺口，并给出关键代码位置。 | completed | 12.14 | 1732 | 8 | 2 | - |
| ag-jv-002 | single | 订单取消时如何校验状态？已发货订单和不存在订单分别会怎样？给出实现位置。 | completed | 14.18 | 1586 | 8 | 2 | - |
| ag-jv-003 | single | BulkDiscount 与 PercentageDiscount 的折扣选择逻辑是什么？bestDiscount 如何选出最优策略？ | completed | 14.19 | 1712 | 8 | 2 | - |
| ag-jv-004 | single | OrderRepository.nextId 的并发缺陷是什么？在 Java 版本里应该怎么修复？ | completed | 12.12 | 1390 | 8 | 2 | - |
| ag-ch-001 | single | 混合检索的 RRF 融合在哪个文件实现？常数 k 是多少？请解释每个分支的权重来源。 | completed | 16.18 | 3923 | 8 | 2 | - |
| ag-ch-002 | single | 一次索引任务失败时，系统如何保证旧快照仍然可用？请指出关键函数和赋值位置。 | completed | 12.18 | 1958 | 8 | 2 | - |

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `agent_develop/CodeHive` | `c424eb42-01a4-4153-a503-f17cefeb53d4` |
| `examples/sample-java` | `1832f3e8-08bd-4571-825a-3b06b5171765` |
| `examples/sample-python` | `e1429107-8073-4ff5-ac42-e628efca2483` |

## Agent Run ID

- `ag-py-001`: `1f17b790-1e22-464f-ba83-b73b43ca186a`
- `ag-py-002`: `bd1881fb-b97d-4922-9d1c-243444b20280`
- `ag-py-003`: `c28d05d5-bb77-4eee-8e10-fa03f442e0fb`
- `ag-py-004`: `efd5bdb3-87d0-447c-94dd-dd447f772e54`
- `ag-jv-001`: `04018cfe-09fe-4fac-aafd-d8b73b014d21`
- `ag-jv-002`: `74faca71-de64-4c86-bb1e-43de2b441352`
- `ag-jv-003`: `3518e81b-ce33-4cce-a9a7-7fd05caefd63`
- `ag-jv-004`: `82d39326-cbf4-486e-bd0e-ae3c3d5c86ce`
- `ag-ch-001`: `464a4641-6b30-4287-bf5f-460a20c3fad8`
- `ag-ch-002`: `48c34a0a-4569-4776-8eff-cbffd3efea7d`
