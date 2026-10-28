# sample-order-service

一个用于 CodeHive 演示与评测的 **Python 示例项目**：小型订单服务，包含分层调用、
抽象基类、策略实现与 pytest 测试。

## 结构

```text
app/
  models.py       Order / OrderItem / OrderStatus（dataclass）
  discount.py     DiscountPolicy 抽象基类 + 两种策略
  repository.py   内存仓储（含一个故意保留的并发风险点）
  service.py      OrderService：报价、下单、取消
tests/
  test_discount.py
  test_order_service.py
```

## 本地运行

```bash
python -m pytest -q
```

## 可用于演示的问题

- “下单流程经过哪些函数？折扣是在哪一步计算的？”
- “`OrderRepository.next_id` 在并发下有什么风险？”
- “`OrderService.create_order` 如果库存预占成功后写订单失败，会发生什么？”
- “新增一个 VIP 折扣策略需要改哪些文件？”
- “取消已发货订单时系统如何阻止？”

## 说明

- `OrderRepository.next_id` 的“读取再自增”不是原子操作，这是刻意保留的并发缺陷，
  用于演示 Analyzer 如何结合调用链给出风险定位。
- 库存预占发生在订单落库之前，且没有补偿逻辑，是第二个可用于影响分析的缺陷。
- 示例不依赖数据库与网络，`pytest` 直接可跑。
