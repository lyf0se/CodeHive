# 实验 E · 端到端分析任务

| 配置 | 值 |
|---|---|
| run_label | `2026-10-28-E-analysis-python-r2` |
| workspace | `examples/sample-python` |
| tasks | `agent_tasks.json` (v0.1) |
| 对话模型 | `qwen/qwen3.7-plus` |
| 向量模型 | `qwen/qwen3.7-text-embedding` |
| prompt_version | `orchestrator-inline-v0.1` |

## 汇总

| 指标 | 值 |
|---|---:|
| 任务数 | 3 |
| 完成数 | 3 |
| 成功率 | 1.0000 |
| 平均耗时 (s) | 28.29 |
| tokens 总数 | 8437 |
| 平均引用数 | 8.00 |

## 逐任务

| ID | 任务 | 状态 | 耗时 (s) | tokens | 引用数 | 步骤 | 评审 |
|---|---|---|---:|---:|---:|---:|---|
| ag-py-001 | 分析 OrderService.create_order 的库存预留与订单持久化流程，指出失败时的补偿缺口，并给出关键代码位置。 | completed | 24.30 | 2404 | 8 | 4 | pass |
| ag-py-002 | 分析 OrderService.cancel_order 的状态校验逻辑：哪些状态不能取消？订单不存在时会发生什么？请给出代码位置。 | completed | 30.27 | 2797 | 8 | 4 | revise |
| ag-py-003 | 分析 best_discount 与 BulkDiscount、PercentageDiscount 的协作方式，说明系统如何选出最优惠折扣。 | completed | 30.31 | 3236 | 8 | 4 | pass |

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-python` | `e1429107-8073-4ff5-ac42-e628efca2483` |

## Agent Run ID

- `ag-py-001`: `0694eec5-36ba-4de3-892a-903a748a1551`
- `ag-py-002`: `649a2c37-a557-4f59-98ed-7569027f4b45`
- `ag-py-003`: `c7a2df0b-a5b1-4da0-b67b-cfb3269e45f0`
