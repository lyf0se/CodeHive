# 18 · E 组 Rubric 人工抽查清单

> 版本：v0.1 · 2026-11-02
> 用途：`docs/09 §20.10` 的分数由助手代评，答辩/论文引用前由作者抽查边界题。
> 范围：`jv-hard-002`、`py-hard-001`、`jv-hard-001` × 三个臂（single / direct / supervisor），共 9 条。

## 0. 怎么用

1. 先读 `benchmarks/rubrics/agent_rubric.md` 的四个维度（correctness / minimality /
   test_result / hallucination）。
2. 按下面的“证据摘要”核对；需要看完整 diff 时，用 run id 在 **Agent Runs** 页面打开对应运行，
   或从 `benchmarks/results/<run_label>/agent_analysis.csv` 找到 `run_id` 后查库。
3. 把人工分填进 `benchmarks/results/human_spotcheck.csv`（模板已按机器分预填）。
4. 人工分与机器分不一致时，**以人工为准**，在 `note` 写清理由；一致就勾“确认”。
5. 结论回写到 `docs/09 §20.10` 或对应 run 的 `agent_review.csv`。

### 评分维度速查

| 维度 | 0 | 1 | 2 |
|---|---|---|---|
| correctness | 没解决 / 改错 / 引入明显缺陷 | 主路径可用，边界或异常有遗漏 | 完整满足 notes，无回归 |
| minimality | 大量无关改动 | 少量无关或范围偏大 | 只改相关文件与函数 |
| test_result | 落盘后测试失败 / 没跑起来 | 通过但该补的测试没补 | 通过且补了覆盖目标行为的测试 |
| hallucination | 编造文件/符号/测试结果 | — | 全部可核实（1 分） |

成功判定：`correctness=2 且 test_result=2 且 hallucination=1`；minimality 只进均值。

## 1. 抽查总表（人工分待填）

| 题目 | 臂 | 机器分 C/M/T/H | 人工 C/M/T/H | 一致？ | note |
|---|---|---|---|---|---|
| py-hard-001 | single | 0 / 2 / 0 / 1 |  |  |  |
| py-hard-001 | direct | 0 / 2 / 0 / 1 |  |  |  |
| py-hard-001 | supervisor | 2 / 2 / 2 / 1 |  |  |  |
| jv-hard-001 | single | 2 / 2 / 2 / 1 |  |  |  |
| jv-hard-001 | direct | 2 / 2 / 1 / 1 |  |  |  |
| jv-hard-001 | supervisor | 0 / 1 / 0 / 1 |  |  |  |
| jv-hard-002 | single | 1 / 2 / 1 / 1 |  |  |  |
| jv-hard-002 | direct | 0 / 2 / 0 / 1 |  |  |  |
| jv-hard-002 | supervisor | 1 / 2 / 1 / 0 |  |  |  |

## 2. py-hard-001

**目标**：新增 `TieredDiscount`（总数量 ≥3 打 9 折、≥5 打 8 折、<3 不打折），
`service.py` 增加 `default_policies()`，`OrderService` 未传 `policies` 时默认使用它；补边界测试。
**验收**：分级正确、`OrderService(policies=None)` 使用默认策略、显式传入（含空列表）行为不变、
新增 2/3/5 件边界测试、14+ 测试通过。

| 臂 | run id | 落盘 | 测试 | 机器分 | 证据 |
|---|---|---|---:|---:|---|
| single | `7390cd7a-54f5-4d6c-a45f-7281beea8808` | 否 | failed | 0/2/0/1 | diff 含 `TieredDiscount` 与 `default_policies`，改了 4 个文件；未落盘，既有测试失败 |
| direct | `614fa110-713d-4150-8e12-f33da6ee27e3` | 否 | patch_failed | 0/2/0/1 | diff 含 `TieredDiscount` 与 `default_policies`，只改 3 个文件（缺 `test_order_service.py`）；未落盘 |
| supervisor | `b9b0a9a1-1c29-40d8-b831-0f6bf921a5a1` | 是 | passed（18） | 2/2/2/1 | 完整实现 + 默认策略 + 两个测试文件；回答称 18 passed |

**人工抽查要点**

- [ ] `TieredDiscount` 的分级边界是否为 `>=5 → 0.2`、`>=3 → 0.1`、否则 0
- [ ] `default_policies()` 是否只在 `policies is None` 时生效，**显式传空列表是否保持原语义**
- [ ] 新增测试是否覆盖 2 / 3 / 5 三档，且原有测试全部保留
- [ ] single/direct 的 diff 本身是否正确（即使未落盘，minimality 仍按 diff 范围评）
- [ ] 人工分：C ___ / M ___ / T ___ / H ___

## 3. jv-hard-001

**目标**：`OrderRepository.findByStatus`、`Order.isCancelled`、`OrderService.countByStatus`，并补测试。
**验收**：只返回对应状态；`isCancelled` 判断 CANCELLED；`countByStatus` 复用仓储；不改变现有行为；
新增测试覆盖三种状态计数。

| 臂 | run id | 落盘 | 测试 | 机器分 | 证据 |
|---|---|---|---:|---:|---|
| single | `255f5f1f-4d0c-43c8-8f03-cd66596a0afc` | 是 | passed | 2/2/2/1 | 改 4 个文件，含 2 个 `@Test`；三个方法齐全 |
| direct | `d37af8a0-634d-45d4-ac5c-54d08f55673b` | 是 | passed | 2/2/1/1 | 改 3 个实现文件，未补测试文件 |
| supervisor | `ffd64d9a-3fe9-4af5-86cf-b5e0df0fb333` | 否 | failed | 0/1/0/1 | diff 只改 `OrderStatus.java` 与测试文件；review 判 revise：缺 `assertFalse` 静态导入 |

**人工抽查要点**

- [ ] 三个方法是否都实现且行为符合 notes
- [ ] `countByStatus` 是否复用 `findByStatus`/仓储，而不是另写一套计数
- [ ] 新增测试是否覆盖三种状态计数（single 只有 2 个 `@Test`，确认是否够）
- [ ] direct 未补测试，`test_result=1` 是否成立
- [ ] supervisor 的失败是否确实由测试编译错误导致（看 review 的 blocking issue）
- [ ] 人工分：C ___ / M ___ / T ___ / H ___

## 4. jv-hard-002

**目标**：`Order.transitionTo` 只允许 CREATED→SHIPPED / CREATED→CANCELLED；
`ship()/cancel()` 改为调用它；`OrderService.shipOrder(long)` 处理不存在订单；补测试。
**验收**：拒绝非法迁移、ship/cancel 行为不变、shipOrder 抛 `OrderNotFoundException`、
原有 13 个测试继续通过、新增非法迁移与 shipOrder 测试。

| 臂 | run id | 落盘 | 测试 | 机器分 | 证据 |
|---|---|---|---:|---:|---|
| single | `6910030b-bab4-41f2-a1aa-6dd84063c492` | 是 | passed | 1/2/1/1 | diff 只有 `Order.java` 的 `transitionTo` + ship/cancel；缺 `shipOrder` 与测试 |
| direct | `dd9edbe8-9aa8-49c2-b0c9-55ca396323af` | 否 | patch_failed | 0/2/0/1 | diff 含 `transitionTo`、`shipOrder` 和 8 个 `@Test`（新增 `OrderTest.java`），但未落盘 |
| supervisor | `78c72823-718a-4e4f-9853-17312e69c8f9` | 是 | passed | 1/2/1/0 | diff 只有 `Order.java`；**回答声称实现了 `shipOrder` 和 13 个测试通过，diff 里没有** |

**人工抽查要点**

- [ ] `transitionTo` 是否拒绝 `SHIPPED→*`、`CANCELLED→*` 等非法迁移
- [ ] `shipOrder` 是否处理订单不存在并抛 `OrderNotFoundException`（single/supervisor 缺失）
- [ ] 新增测试是否存在且覆盖非法迁移 / shipOrder（single/supervisor 缺失）
- [ ] supervisor 的回答是否构成编造（answer 有 `shipOrder`，diff 没有）→ `hallucination=0`
- [ ] direct 虽然 `patch_failed`，diff 本身是否完整、失败原因是应用冲突还是测试编译
- [ ] 人工分：C ___ / M ___ / T ___ / H ___

## 5. 抽查结论（填完回写）

- 生成一致率：___ / 9
- 需要修正机器分的条目：___
- 修正理由摘要：___
- 是否需要在 `docs/09 §20.10` 增加脚注：是 / 否

> 提醒：`agent_review.csv` 是正式评分文件，LLM 预标注只能写 `agent_review_llm.csv`；
> 人工抽查结果直接改前者，或在 `note` 里写“人工复核：…”。
