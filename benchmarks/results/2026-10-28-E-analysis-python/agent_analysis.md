# 实验 E · 端到端分析任务

| 配置 | 值 |
|---|---|
| run_label | `2026-10-28-E-analysis-python` |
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
| 平均耗时 (s) | 27.00 |
| tokens 总数 | 7423 |
| 平均引用数 | 8.00 |

## 逐任务

| ID | 任务 | 状态 | 耗时 (s) | tokens | 引用数 | 步骤 | 评审 |
|---|---|---|---:|---:|---:|---:|---|
| ag-py-001 | 分析 OrderService.create_order 的库存预留与订单持久化流程，指出失败时的补偿缺口，并给出关键代码位置。 | completed | 22.29 | 2222 | 8 | 4 | pass |
| ag-py-002 | 分析 OrderService.cancel_order 的状态校验逻辑：哪些状态不能取消？订单不存在时会发生什么？请给出代码位置。 | completed | 30.37 | 2368 | 8 | 4 | revise |
| ag-py-003 | 分析 best_discount 与 BulkDiscount、PercentageDiscount 的协作方式，说明系统如何选出最优惠折扣。 | completed | 28.35 | 2833 | 8 | 4 | revise |

## 索引快照

| 工作区 | index_job_id |
|---|---|
| `examples/sample-python` | `e1429107-8073-4ff5-ac42-e628efca2483` |

## Agent Run ID

- `ag-py-001`: `8e9f2ef3-fbcf-45f8-9eb0-f26b98b1b5d1`
- `ag-py-002`: `460a336f-50b0-4058-a1f1-84d14af8674e`
- `ag-py-003`: `0e70d1da-2269-4def-9200-9cb0e383ecc3`
