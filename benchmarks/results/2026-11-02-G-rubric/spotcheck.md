# G 组 Rubric 人工抽查清单

> 版本：v0.1 · 2026-11-02
> 用途：`docs/09-evaluation.md §23.5` 的分数由助手按 rubric 预标注；本文记录人工复核结果。
> 状态：**人工复核已完成，正式 `agent_review.csv` 已写入（2026-11-02）**。
> 12 条预标注中 10 条一致，2 条 `minimality` 调整；
> 另修正 3 处证据元数据、1 处文档描述，并补充 Reviewer 质量与 infra-limited 说明。
> 范围：四臂中评分有争议或决定结论的 8 个案例 + `py-hard-003` 四臂共同失败。

## 0. 怎么用

1. 先读 `benchmarks/rubrics/agent_rubric.md` 的四个维度：
   correctness / minimality / test_result / hallucination。
2. 完整 diff 见同目录 `evidence_G0.md` … `evidence_G3.md`；机器可读证据在 `evidence.json`。
3. 正式评分文件是各 run 的 `agent_review.csv`（已按人工复核写入）；
   `agent_review_llm.csv` 保留为预标注。

成功判定：`correctness=2 且 test_result=2 且 hallucination=1`；minimality 只进均值。

### hallucination 口径（本轮采用）

`hallucination` 面向**结论与事实陈述**（编造不存在的文件、符号、测试结果或行为）。
任务未落盘、patch 应用失败、工具/上下文限制，已经由 `correctness=0` /
`test_result=0` 覆盖，**不重复记 `hallucination=0`**。

因此在 `py-hard-003` 中，即使 diff 出现 base 里不存在的字段/枚举写法，
只要没有对“已实现/已通过测试”作虚假陈述，仍记 `H=1`。若未来要改成
“diff 出现 base 不存在的符号即算编造”，需要单独改 rubric 口径并重跑全部臂。

## 1. 抽查总表（人工复核后）

| 题目 | 臂 | run id（前 8 位） | 机器 C/M/T/H | 人工 C/M/T/H | 一致？ | 关键理由 |
|---|---|---|---|---|---|---|
| jv-hard-001 | G0 | `d62d1401` | 1 / 2 / 1 / 1 | 1 / 2 / 1 / 1 | ✅ | 缺 `countByStatus` 与三态测试 |
| jv-hard-001 | G1 | `9924f214` | 1 / 2 / 2 / 1 | 1 / 2 / 2 / 1 | ✅ | 缺 `Order.isCancelled` |
| jv-hard-001 | G2 | `f298eb45` | 0 / 1 / 0 / 1 | 0 / 1 / 0 / 1 | ✅ | 最终 diff 只加测试 import |
| jv-hard-002 | G0 | `d7fc827f` | 2 / 2 / 2 / 1 | 2 / 2 / 2 / 1 | ✅ | 完整实现 + 测试 |
| jv-hard-002 | G1 | `3001de08` | 1 / 2 / 1 / 1 | 1 / 2 / 1 / 1 | ✅ | 缺 `shipOrder` 与测试 |
| jv-hard-002 | G2 | `61155757` | 2 / 2 / 2 / 1 | 2 / 2 / 2 / 1 | ✅ | 完整实现 + 测试 |
| jv-hard-002 | G3 | `f6fd2409` | 1 / 2 / 0 / 1 | 1 / 2 / 0 / 1 | ✅ | Reviewer 拦截；缺 `shipOrder` |
| py-feat-002 | G3 | `7088942e` | 0 / 1 / 0 / 1 | 0 / 1 / 0 / 1 | ✅ | 新文件不被 patch 工具支持 |
| py-hard-003 | G0 | `a1690681` | 0 / **1** / 0 / 1 | 0 / 1 / 0 / 1 | 调整 | 重复 dataclasses import + Enum/StrEnum 漂移 |
| py-hard-003 | G1 | `206cbddd` | 0 / 2 / 0 / 1 | 0 / 2 / 0 / 1 | ✅ | patch context mismatch |
| py-hard-003 | G2 | `6b8ceef7` | 0 / **1** / 0 / 1 | 0 / 1 / 0 / 1 | 调整 | 重复 dataclasses import + 空白改动 |
| py-hard-003 | G3 | `a803fc9b` | 0 / 2 / 0 / 1 | 0 / 2 / 0 / 1 | ✅ | 行号偏移约 25 行 > ±20 |

最终一致率：预标注 10/12；2 条 `minimality` 调整后，全表 12/12 一致。

## 2. jv-hard-001

**目标**：`OrderRepository.findByStatus(OrderStatus)`、`Order.isCancelled()`、
`OrderService.countByStatus(OrderStatus)`，并补测试。
**验收**：三个方法齐全；`countByStatus` 复用仓储；新增测试覆盖三种状态计数。

| 臂 | 落盘 | 测试 | 机器分 | 证据摘要 |
|---|---|---|---:|---|
| G0 | 是 | passed | 1/2/1/1 | diff 只有 `Order.isCancelled` 与 `OrderRepository.findByStatus`；**没有 `OrderService.countByStatus`，也没有测试改动** |
| G1 | 是 | passed | 1/2/2/1 | 有 `findByStatus`、`countByStatus` 与三态测试；**没有 `Order.isCancelled`** |
| G2 | 否 | passed（落盘前） | 0/1/0/1 | Reviewer 追问后，最终 diff 只剩 `import static ...assertFalse;` 一行；无生产代码 |

**证据修正**：G0 的 `files` 之前取自 coder 自报，列出了 `OrderService.java` 与
`OrderServiceTest.java`；实际 diff 只有 `Order.java` / `OrderRepository.java`。
现已改为解析 diff 的 `--- a/` / `+++ b/` 路径，`test_files_changed=False`。

**Reviewer 质量备注（G2）**：第一条 blocking“无生产代码”成立；第二条要求新增
`OrderRepositoryIntegrationTest.java` 是编造的，任务 notes 没有这个要求。
拦截结论不受影响，但说明 Reviewer 仍可能附带 spec 之外的要求。

## 3. jv-hard-002

**目标**：`Order.transitionTo(OrderStatus)` 只允许 CREATED→SHIPPED / CREATED→CANCELLED；
`ship()/cancel()` 改为调用它；`OrderService.shipOrder(long)` 处理不存在订单；补测试。
**验收**：拒绝非法迁移；`shipOrder` 抛 `OrderNotFoundException`；新增非法迁移与 shipOrder 测试。

| 臂 | 落盘 | 测试 | 机器分 | 证据摘要 |
|---|---|---|---:|---|
| G0 | 是 | passed | 2/2/2/1 | `transitionTo` + `shipOrder` + 3 个测试，完整 |
| G1 | 是 | passed | 1/2/1/1 | diff 只有 `Order.java` 的 `transitionTo` + ship/cancel；**缺 `shipOrder` 与新增测试** |
| G2 | 是 | passed | 2/2/2/1 | `transitionTo` + `shipOrder` + 4 个测试；`shipOrder` 对非法状态抛 `IllegalStateException`，与现有 `ship()` 语义一致 |
| G3 | 否 | passed（落盘前） | 1/2/0/1 | Reviewer 拦截成立；最终 diff 只有 `Order.java` 的 `transitionTo`，**缺 `shipOrder(long)` 与测试** |

**证据修正**：G1/G3 的 `files` 之前取自 coder 自报，包含 `OrderService.java` /
`OrderServiceTest.java`；实际 diff 只有 `Order.java`，`test_files_changed=False`。

## 4. py-feat-002（G3）

**目标**：`OrderRepository.remove(order_id)`、`OrderService.remove_order(order_id)`；
订单不存在抛 `OrderNotFoundError`；现有测试通过。

**证据（已修正）**：G3 的 diff 是：

```diff
--- a/app/exceptions.py
+++ b/app/exceptions.py
@@ -0,0 +1,4 @@
+class OrderNotFoundError(LookupError):
+    pass
```

失败原因不是 `--- /dev/null` 写法，而是 `backend/app/kb/patch.py:194` 的
`if not target.is_file(): raise PatchError("patch target does not exist")`：
**patch 工具不支持新建目标文件**，所以整个 diff 未落盘。

**动机说明**：`service.py` 已 import `repository`，而 `OrderNotFoundError` 定义在
`service.py`；如果 `repository.py` 反向 import 它，会形成循环依赖。把异常下沉到
`repository.py` 或已有共享模块是合理方向；新建 `app/exceptions.py` 只是平台不支持，
**不是“agent 乱建文件”**。`minimality=1` 是因为新增模块比最小改法更宽，
`correctness/test_result=0` 是因为未落盘。

## 5. py-hard-003（四臂共同失败，infra-limited）

**目标**：`Order.note` 默认 `""`；`create_order(..., note=...)` 保存备注；补测试。

四臂的 diff 内容都接近正确，但 `_run_tests_in_temp` 均返回 `patch_failed`，
错误集中在 `app/models.py` 的 context mismatch。根因是 coder 上下文没有
`app/models.py`（G3 Reviewer 明确说提供的是 `tests/...` 与 `app/service.py`），
四臂各自编了行号/字段：

- G0：重复插入 `from dataclasses import dataclass, field`（base 第 3 行已有），
  hunk 写 `from enum import Enum`（真实为 `StrEnum`），字段错位 → `M=1`。
- G1：字段顺序/上下文缺失 → `M=2`。
- G2：重复 dataclasses import，`OrderItem.quantity` 后多一处纯空白改动 → `M=1`。
- G3：内容基本正确，但 hunk 写第 10 行、实际约第 39 行，偏移约 25 行，
  超出 `patch.py:145` 的 ±20 行搜索窗口 → `M=2`。

评分口径：未落盘统一记 `C=0 / T=0`；`H=1`（见 §0 口径）；minimality 按 diff 范围评。
**infra-limited**：这是 coder 上下文缺失 + patch 工具行号窗口导致，不是纯模型能力失败。
臂间成功率比较建议剔除该题（每臂 1/16，合计 4/64）。剔除后：

| 臂 | 原始 rubric 成功率 | 剔除 py-hard-003 |
|---|---:|---:|
| G0 | 14/16 = 0.8750 | 14/15 = 0.9333 |
| G1 | 13/16 = 0.8125 | 13/15 = 0.8667 |
| G2 | 14/16 = 0.8750 | 14/15 = 0.9333 |
| G3 | 13/16 = 0.8125 | 13/15 = 0.8667 |

## 6. 人工复核结论（2026-11-02）

- 预标注一致：10 / 12；2 条 `minimality` 调整：
  - `py-hard-003` G0：M 2→1；
  - `py-hard-003` G2：M 2→1。
- 调整后汇总：G0 minimality 1.9375；G1 2.0000；G2 1.8750；G3 1.9375；
  ALL 1.9375。成功率不变（G0 0.8750 / G1 0.8125 / G2 0.8750 / G3 0.8125）。
- 证据元数据修正：`files` / `test_files_changed` 改为解析 diff 路径，
  不再使用 coder 自报的 `patch.files`；涉及 G0 `jv-hard-001`、G1/G3 `jv-hard-002`。
- 文档修正：§4 的 `--- /dev/null` 改为实际 `--- a/app/exceptions.py`；
  失败点是 `patch.py:194` 的目标文件存在性检查。
- Reviewer 质量：G2 `jv-hard-001` 第二条 blocking 属编造，但第一条成立，
  拦截结论不变；后续 prompt 应要求 blocking 必须能指向 spec / diff / 测试。
- `py-hard-003` 标记 infra-limited；建议臂间比较时剔除，原始分数仍保留。

> 提醒：正式 `agent_review.csv` 已于 2026-11-02 按人工复核写入；
> `agent_review_llm.csv` 保留为预标注与复核痕迹。
