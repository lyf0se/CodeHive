# 实验 E · 端到端分析任务

| 配置 | 值 |
|---|---|
| run_label | `2026-10-28-E-analysis-python-v02` |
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
| 平均耗时 (s) | 26.99 |
| tokens 总数 | 7452 |
| 平均引用数 | 8.00 |

## 逐任务

| ID | 任务 | 状态 | 耗时 (s) | tokens | 引用数 | 步骤 | 评审 |
|---|---|---|---:|---:|---:|---:|---|
| ag-py-001 | 分析 OrderService.create_order 的库存预留与订单持久化流程，指出失败时的补偿缺口，并给出关键代码位置。 | completed | 28.37 | 2685 | 8 | 4 | revise |
| ag-py-002 | 分析 OrderService.cancel_order 的状态校验逻辑：哪些状态不能取消？订单不存在时会发生什么？请给出代码位置。 | completed | 28.33 | 2492 | 8 | 4 | revise |
| ag-py-003 | 分析 best_discount 与 BulkDiscount、PercentageDiscount 的协作方式，说明系统如何选出最优惠折扣。 | completed | 24.26 | 2275 | 8 | 4 | pass |

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-python` | `e1429107-8073-4ff5-ac42-e628efca2483` |

## Agent Run ID

- `ag-py-001`: `f8ae37bb-3ff4-4e46-94d2-83c6e2877463`
- `ag-py-002`: `424c2c69-b42b-40c2-90f8-865eb01de5c0`
- `ag-py-003`: `9d1aa14c-7c61-40a1-bd90-4682626ce69f`
