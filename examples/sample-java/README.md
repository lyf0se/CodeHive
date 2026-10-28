# sample-order-service（Java）

用于 CodeHive 演示与评测的 **Java 示例项目**：Maven + JUnit 5 的小型订单服务，
包含接口、实现类、继承式策略与跨类调用。

## 结构

```text
src/main/java/com/codehive/sample/order/
  Order.java            订单聚合
  OrderItem.java        record 行项目
  OrderStatus.java      enum
  OrderRepository.java  内存仓储（含并发风险点）
  InventoryClient.java  库存端口
  DiscountPolicy.java   折扣接口
  PercentageDiscount.java
  BulkDiscount.java
  OrderService.java     报价 / 下单 / 取消
  InvalidOrderException.java
  OrderNotFoundException.java
src/test/java/...        JUnit 5 测试
```

## 本地运行

```bash
mvn -q -B test
```

## 可用于演示的问题

- “`OrderService.createOrder` 的完整调用链是什么？”
- “`DiscountPolicy` 有哪些实现？它们分别在哪里被调用？”
- “`OrderRepository.nextId` 是否存在并发风险？”
- “新增 VIP 折扣需要修改哪些类？”
- “为什么 `cancelOrder` 要检查 `OrderStatus.SHIPPED`？”

## 说明

- `OrderRepository.nextId` 的 read-then-increment 是刻意保留的并发缺陷。
- 库存预占发生在订单落库之前，且失败时不补偿，可作为影响分析的第二个案例。
- 项目不依赖 Spring，只依赖 JUnit 5，保证 `mvn test` 在离线沙箱中也能跑通。
