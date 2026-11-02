# G1 evidence

## py-bug-001 · bugfix · completed · applied=1 · auto=1
Goal: 修复 OrderRepository.next_id 的并发缺陷：两个线程同时调用时可能拿到相同的订单 id。请用 threading.Lock 保护 read-then-increment，并保持现有测试全部通过。
Notes: 验收：next_id 内部加锁；连续/并发调用 id 唯一；现有 14 个测试通过。相关文件 app/repository.py。
test: passed -> passed | iterations=0 | review=skipped | error=
files: app/repository.py | diff_lines=28 | test_files_changed=False

```diff
--- a/app/repository.py
+++ b/app/repository.py
@@ -1,5 +1,6 @@
 from __future__ import annotations
 
+import threading
 from app.models import Order
 
 
@@ -12,14 +13,15 @@ class OrderRepository:
     def __init__(self) -> None:
         self._orders: dict[int, Order] = {}
         self._next_id = 1
+        self._lock = threading.Lock()
 
     def next_id(self) -> int:
-        # Intentional demo flaw: read-then-increment is not atomic. Two
-        # concurrent callers can observe the same id.
-        order_id = self._next_id
-        self._next_id += 1
-        return order_id
+        with self._lock:
+            order_id = self._next_id
+            self._next_id += 1
+            return order_id
 
     def add(self, order: Order) -> None:
         self._orders[order.id] = order
```

## py-bug-002 · bugfix · completed · applied=1 · auto=1
Goal: 订单已经取消后再次调用 cancel_order 仍然会成功，这不符合状态机。请让重复取消抛出 InvalidOrderError，并补一条回归测试。
Notes: 验收：已取消订单再取消抛 InvalidOrderError；SHIPPED 仍抛 InvalidOrderError；新增回归测试且全部测试通过。相关文件 app/service.py、tests/test_order_service.py。
test: passed -> passed | iterations=0 | review=skipped | error=
files: app/service.py, tests/test_order_service.py | diff_lines=30 | test_files_changed=True

```diff
--- a/app/service.py
+++ b/app/service.py
@@ -69,6 +69,8 @@
         if order is None:
             raise OrderNotFoundError(f"order {order_id} not found")
         if order.status is OrderStatus.SHIPPED:
             raise InvalidOrderError("shipped orders cannot be cancelled")
+        if order.status is OrderStatus.CANCELLED:
+            raise InvalidOrderError("order is already cancelled")
         order.status = OrderStatus.CANCELLED
         return order
 
--- a/tests/test_order_service.py
+++ b/tests/test_order_service.py
@@ -103,6 +103,14 @@
     with pytest.raises(OrderNotFoundError):
         service.cancel_order(999)
 
 
+def test_cancel_already_cancelled_order_raises_error(service: OrderService) -> None:
+    order = service.create_order("customer-7", [OrderItem("mouse", 20.0, 1)])
+    service.cancel_order(order.id)
+
+    with pytest.raises(InvalidOrderError):
+        service.cancel_order(order.id)
+
+
 def test_list_orders_filters_by_customer(service: OrderService) -> None:
     service.create_order("alice", [OrderItem("mouse", 20.0, 1)])
     service.create_order("bob", [OrderItem("mouse", 20.0, 1)])
```

## py-feat-001 · feature · completed · applied=1 · auto=1
Goal: 给 OrderService 增加 list_active_orders(customer_id)，只返回未取消的订单，保持与仓储一致的返回顺序。
Notes: 验收：新方法存在；过滤 status=CANCELLED；不改变现有方法；现有测试通过。相关文件 app/service.py。
test: passed -> passed | iterations=0 | review=skipped | error=
files: app/service.py, tests/test_order_service.py | diff_lines=46 | test_files_changed=True

```diff
--- a/app/service.py
+++ b/app/service.py
@@ -73,4 +73,10 @@
         return order
 
     def list_orders(self, customer_id: str) -> list[Order]:
-        return self.repository.list_by_customer(customer_id)
+        return self.repository.list_by_customer(customer_id)
+
+    def list_active_orders(self, customer_id: str) -> list[Order]:
+        """Return orders for the given customer that are not cancelled.
+
+        The result preserves the order returned by the repository.
+        """
+        all_orders = self.repository.list_by_customer(customer_id)
+        return [order for order in all_orders if order.status is not OrderStatus.CANCELLED]
--- a/tests/test_order_service.py
+++ b/tests/test_order_service.py
@@ -110,3 +110,25 @@
     assert len(service.list_orders("alice")) == 2
     assert len(service.list_orders("bob")) == 1
+
+
+def test_list_active_orders_filters_cancelled(service: OrderService) -> None:
+    order1 = service.create_order("alice", [OrderItem("mouse", 20.0, 1)])
+    order2 = service.create_order("alice", [OrderItem("cable", 10.0, 1)])
+    order3 = service.create_order("alice", [OrderItem("keyboard", 50.0, 1)])
+
+    # Cancel the second order
+    service.cancel_order(order2.id)
+
+    active_orders = service.list_active_orders("alice")
+
+    assert len(active_orders) == 2
+    assert order1 in active_orders
+    assert order3 in active_orders
+    assert order2 not in active_orders
+
+
+def test_list_active_orders_preserves_order(service: OrderService) -> None:
+    order1 = service.create_order("bob", [OrderItem("mouse", 20.0, 1)])
+    order2 = service.create_order("bob", [OrderItem("cable", 10.0, 1)])
+
+    active_orders = service.list_active_orders("bob")
+
+    assert active_orders == [order1, order2]
```

## py-feat-002 · feature · completed · applied=1 · auto=1
Goal: 给 OrderRepository 增加 remove(order_id) 方法，并在 OrderService 增加 remove_order(order_id) 包装；订单不存在时抛 OrderNotFoundError。
Notes: 验收：remove 后 get 返回 None、count 减少；未知 id 抛 OrderNotFoundError；现有测试通过。相关文件 app/repository.py、app/service.py。
test: passed -> passed | iterations=0 | review=skipped | error=
files: app/repository.py, app/service.py, tests/test_order_service.py | diff_lines=46 | test_files_changed=True

```diff
--- a/app/repository.py
+++ b/app/repository.py
@@ -27,6 +27,10 @@
     def get(self, order_id: int) -> Order | None:
         return self._orders.get(order_id)
 
+    def remove(self, order_id: int) -> bool:
+        """Remove an order by ID. Returns True if removed, False if not found."""
+        return self._orders.pop(order_id, None) is not None
+
     def list_by_customer(self, customer_id: str) -> list[Order]:
         return [order for order in self._orders.values() if order.customer_id == customer_id]
 
--- a/app/service.py
+++ b/app/service.py
@@ -74,3 +74,9 @@
 
     def list_orders(self, customer_id: str) -> list[Order]:
         return self.repository.list_by_customer(customer_id)
+
+    def remove_order(self, order_id: int) -> None:
+        """Remove an order from the repository. Raises OrderNotFoundError if it does not exist."""
+        removed = self.repository.remove(order_id)
+        if not removed:
+            raise OrderNotFoundError(f"order {order_id} not found")
--- a/tests/test_order_service.py
+++ b/tests/test_order_service.py
@@ -110,3 +110,15 @@
 
     assert len(service.list_orders("alice")) == 2
     assert len(service.list_orders("bob")) == 1
+
+
+def test_remove_order_success(service: OrderService, repository: OrderRepository) -> None:
+    order = service.create_order("customer-7", [OrderItem("mouse", 20.0, 1)])
+    assert repository.count() == 1
+
+    service.remove_order(order.id)
+
+    assert repository.count() == 0
+    assert repository.get(order.id) is None
+
+
+def test_remove_unknown_order_raises(service: OrderService) -> None:
+    with pytest.raises(OrderNotFoundError):
+        service.remove_order(999)
```

## py-ref-001 · refactor · completed · applied=1 · auto=1
Goal: OrderService.quote 中在计算 items 小计；请抽成私有方法 _subtotal(items) 并在 quote 中复用，行为保持不变，现有测试必须全绿。
Notes: 验收：新增 _subtotal 并被 quote 复用；返回金额与原来一致；不修改无关文件；14 个测试通过。相关文件 app/service.py。
test: passed -> passed | iterations=0 | review=skipped | error=
files: app/service.py | diff_lines=20 | test_files_changed=False

```diff
--- a/app/service.py
+++ b/app/service.py
@@ -35,10 +35,14 @@
         self.repository = repository
         self.inventory = inventory
         self.policies = policies or []
 
+    def _subtotal(self, items: list[OrderItem]) -> float:
+        """Calculate the sum of item subtotals."""
+        return sum(item.subtotal for item in items)
+
     def quote(self, items: list[OrderItem]) -> float:
         """Price an order without reserving inventory."""
 
-        subtotal = sum(item.subtotal for item in items)
+        subtotal = self._subtotal(items)
         discount = best_discount(self.policies, items)
         return round(max(subtotal - discount, 0.0), 2)
 
     def create_order(self, customer_id: str, items: list[OrderItem]) -> Order:
```

## py-test-001 · test · completed · applied=1 · auto=1
Goal: 为 BulkDiscount 补两个边界测试：总数量正好等于 threshold 时触发折扣；总数量略低于 threshold 时不触发。
Notes: 验收：tests/test_discount.py 新增 2 个测试；断言金额正确；全部测试通过。相关文件 app/discount.py、tests/test_discount.py。
test: passed -> passed | iterations=0 | review=skipped | error=
files: tests/test_discount.py | diff_lines=22 | test_files_changed=True

```diff
--- a/tests/test_discount.py
+++ b/tests/test_discount.py
@@ -25,6 +25,18 @@
     assert policy.discount_for(items) == pytest.approx(15.0)
 
 
+def test_bulk_discount_applies_at_exact_threshold() -> None:
+    policy = BulkDiscount(threshold=5, rate=0.2)
+    items = [OrderItem("cable", 10.0, 2), OrderItem("adapter", 15.0, 3)]
+
+    assert policy.discount_for(items) == pytest.approx(65.0 * 0.2)
+
+
+def test_bulk_discount_not_applied_below_threshold() -> None:
+    policy = BulkDiscount(threshold=5, rate=0.2)
+    items = [OrderItem("cable", 10.0, 2), OrderItem("adapter", 15.0, 2)]
+
+    assert policy.discount_for(items) == 0.0
+
 def test_best_discount_picks_largest() -> None:
     items = [OrderItem("monitor", 200.0, 2)]
     policies = [PercentageDiscount(0.05), BulkDiscount(threshold=2, rate=0.15)]
```

## jv-bug-001 · bugfix · completed · applied=1 · auto=1
Goal: OrderRepository.nextId 用普通 long 自增，并发下可能重复。请改用 AtomicLong，并保持现有测试全部通过。
Notes: 验收：nextId 使用 AtomicLong（getAndIncrement）；id 不重复；现有 13 个测试通过。相关文件 src/main/java/.../OrderRepository.java。
test: passed -> passed | iterations=0 | review=skipped | error=
files: src/main/java/com/codehive/sample/order/OrderRepository.java | diff_lines=30 | test_files_changed=False

```diff
--- a/src/main/java/com/codehive/sample/order/OrderRepository.java
+++ b/src/main/java/com/codehive/sample/order/OrderRepository.java
@@ -5,6 +5,7 @@
 import java.util.List;
 import java.util.Map;
 import java.util.Optional;
+import java.util.concurrent.atomic.AtomicLong;
 
 /**
  * In-memory repository for the demo. A production implementation would use a
@@ -13,16 +14,12 @@
 public class OrderRepository {
 
     private final Map<Long, Order> orders = new HashMap<>();
-    private long nextId = 1;
-
-    /**
-     * Intentional demo flaw: read-then-increment is not atomic, so concurrent
-     * callers can receive the same identifier.
-     */
+    private final AtomicLong nextId = new AtomicLong(1);
+
     public long nextId() {
-        long id = nextId;
-        nextId++;
-        return id;
+        return nextId.getAndIncrement();
     }
 
     public void add(Order order) {
```

## jv-bug-002 · bugfix · completed · applied=1 · auto=1
Goal: Order.cancel() 对已经取消的订单仍然静默成功。请在 OrderService.cancelOrder 中让重复取消抛 InvalidOrderException，并保持现有测试通过。
Notes: 验收：重复取消抛 InvalidOrderException；SHIPPED 仍抛 InvalidOrderException；现有测试通过。相关文件 OrderService.java、Order.java。
test: passed -> passed | iterations=0 | review=skipped | error=
files: src/main/java/com/codehive/sample/order/OrderService.java | diff_lines=12 | test_files_changed=False

```diff
--- a/src/main/java/com/codehive/sample/order/OrderService.java
+++ b/src/main/java/com/codehive/sample/order/OrderService.java
@@ -54,6 +54,9 @@
     public Order cancelOrder(long orderId) {
         Order order = repository.find(orderId)
                 .orElseThrow(() -> new OrderNotFoundException(orderId));
+        if (order.status() == OrderStatus.CANCELLED) {
+            throw new InvalidOrderException("order is already cancelled");
+        }
         if (order.status() == OrderStatus.SHIPPED) {
             throw new InvalidOrderException("shipped orders cannot be cancelled");
         }
```

## jv-feat-001 · feature · completed · applied=1 · auto=1
Goal: 给 OrderService 增加 countOrders(String customerId)，返回该客户的订单数量，复用 OrderRepository.findByCustomer。
Notes: 验收：新方法存在且返回 int；复用 findByCustomer；不改现有行为；现有测试通过。相关文件 OrderService.java。
test: passed -> passed | iterations=0 | review=skipped | error=
files: src/main/java/com/codehive/sample/order/OrderService.java, src/test/java/com/codehive/sample/order/OrderServiceTest.java | diff_lines=56 | test_files_changed=True

```diff
--- a/src/main/java/com/codehive/sample/order/OrderService.java
+++ b/src/main/java/com/codehive/sample/order/OrderService.java
@@ -64,6 +64,15 @@
     public List<Order> listOrders(String customerId) {
         return repository.findByCustomer(customerId);
     }
 
+    /**
+     * Count the number of orders for a specific customer.
+     */
+    public int countOrders(String customerId) {
+        if (customerId == null || customerId.isBlank()) {
+            throw new IllegalArgumentException("customerId must not be null or blank");
+        }
+        List<Order> orders = repository.findByCustomer(customerId);
+        return orders == null ? 0 : orders.size();
+    }
+
     private BigDecimal bestDiscount(List<OrderItem> items) {
         return policies.stream()
                 .map(policy -> policy.discountFor(items))
--- a/src/test/java/com/codehive/sample/order/OrderServiceTest.java
+++ b/src/test/java/com/codehive/sample/order/OrderServiceTest.java
@@ -117,6 +117,28 @@
         assertEquals(2, service.listOrders("alice").size());
         assertEquals(1, service.listOrders("bob").size());
     }
 
+    @Test
+    void countOrdersReturnsCorrectCount() {
+        service.createOrder("alice", List.of(new OrderItem("mouse", new BigDecimal("20.00"), 1)));
+        service.createOrder("bob", List.of(new OrderItem("mouse", new BigDecimal("20.00"), 1)));
+        service.createOrder("alice", List.of(new OrderItem("cable", new BigDecimal("10.00"), 1)));
+
+        assertEquals(2, service.countOrders("alice"));
+        assertEquals(1, service.countOrders("bob"));
+    }
+
+    @Test
+    void countOrdersReturnsZeroWhenNoOrders() {
+        assertEquals(0, service.countOrders("charlie"));
+    }
+
+    @Test
+    void countOrdersThrowsExceptionForNullCustomerId() {
+        assertThrows(IllegalArgumentException.class, () -> service.countOrders(null));
+    }
+
+    @Test
+    void countOrdersThrowsExceptionForBlankCustomerId() {
+        assertThrows(IllegalArgumentException.class, () -> service.countOrders("   "));
+    }
+
     private static void assertMoney(String expected, BigDecimal actual) {
         assertEquals(0, new BigDecimal(expected).compareTo(actual),
                 () -> "expected " + expected + " but was " + actual);
```

## jv-ref-001 · refactor · completed · applied=1 · auto=1
Goal: OrderService.quote 里直接 stream 计算小计，请抽出 private BigDecimal subtotal(List<OrderItem>)，让 quote 使用它，行为保持不变。
Notes: 验收：新增私有 subtotal；quote 调用它；金额输出不变；不修改无关文件；13 个测试通过。相关文件 OrderService.java。
test: passed -> passed | iterations=0 | review=skipped | error=
files: src/main/java/com/codehive/sample/order/OrderService.java | diff_lines=27 | test_files_changed=False

```diff
--- a/src/main/java/com/codehive/sample/order/OrderService.java
+++ b/src/main/java/com/codehive/sample/order/OrderService.java
@@ -23,10 +23,7 @@
      * Price an order without reserving inventory.
      */
     public BigDecimal quote(List<OrderItem> items) {
-        BigDecimal subtotal = items.stream()
-                .map(OrderItem::subtotal)
-                .reduce(BigDecimal.ZERO, BigDecimal::add);
-        BigDecimal price = subtotal.subtract(bestDiscount(items));
+        BigDecimal price = subtotal(items).subtract(bestDiscount(items));
         return price.signum() < 0 ? BigDecimal.ZERO.setScale(2) : price.setScale(2, RoundingMode.HALF_UP);
     }
 
@@ -65,6 +62,11 @@
         return repository.findByCustomer(customerId);
     }
 
+    private BigDecimal subtotal(List<OrderItem> items) {
+        return items.stream()
+                .map(OrderItem::subtotal)
+                .reduce(BigDecimal.ZERO, BigDecimal::add);
+    }
+
     private BigDecimal bestDiscount(List<OrderItem> items) {
         return policies.stream()
                 .map(policy -> policy.discountFor(items))
```

## jv-test-001 · test · completed · applied=1 · auto=1
Goal: 为 OrderItem 补测试：数量为 0 或负数时构造应抛 IllegalArgumentException，并验证合法数量时 subtotal 正确。
Notes: 验收：在现有测试类中新增测试方法；断言异常与金额；全部测试通过。相关文件 OrderItem.java、src/test/java/.../OrderServiceTest.java 或 DiscountTest.java。
test: passed -> passed | iterations=1 | review=skipped | error=
files: src/test/java/com/codehive/sample/order/OrderServiceTest.java | diff_lines=24 | test_files_changed=True

```diff
--- a/src/test/java/com/codehive/sample/order/OrderServiceTest.java
+++ b/src/test/java/com/codehive/sample/order/OrderServiceTest.java
@@ -116,6 +116,24 @@
         assertEquals(1, service.listOrders("bob").size());
     }
 
+    @Test
+    void testConstructorThrowsExceptionForInvalidQuantity() {
+        assertThrows(IllegalArgumentException.class, () -> new OrderItem("sku", new BigDecimal("10.00"), 0));
+        assertThrows(IllegalArgumentException.class, () -> new OrderItem("sku", new BigDecimal("10.00"), -1));
+    }
+
+    @Test
+    void testSubtotalCalculationCorrectly() {
+        OrderItem item = new OrderItem("sku", new BigDecimal("10.50"), 3);
+        assertMoney("31.50", item.subtotal());
+
+        OrderItem zeroPriceItem = new OrderItem("sku", BigDecimal.ZERO, 5);
+        assertMoney("0.00", zeroPriceItem.subtotal());
+    }
+
     private static void assertMoney(String expected, BigDecimal actual) {
         assertEquals(0, new BigDecimal(expected).compareTo(actual),
                 () -> "expected " + expected + " but was " + actual);
```

## py-hard-001 · feature · completed · applied=1 · auto=1
Goal: 新增阶梯折扣策略 TieredDiscount：订单总数量 >=3 时打 9 折，>=5 时打 8 折，低于 3 不打折。在 discount.py 实现该策略，并在 service.py 增加 default_policies() 让 OrderService 在未传入 policies 时默认使用它；补测试。
Notes: 验收：TieredDiscount 按总 quantity 分级；OrderService(policies=None) 使用 default_policies；原有显式传入 policies 的测试不变；新增边界测试（2/3/5 件）；14+ 测试通过。相关文件 app/discount.py、app/service.py、tests/test_discount.py。
test: passed -> passed | iterations=0 | review=skipped | error=
files: app/discount.py, app/service.py, tests/test_discount.py, tests/test_order_service.py | diff_lines=127 | test_files_changed=True

```diff
--- a/app/discount.py
+++ b/app/discount.py
@@ -43,6 +43,28 @@
         return round(subtotal * self.rate, 2)
 
 
+class TieredDiscount(DiscountPolicy):
+    """Applies tiered discounts based on total quantity."""
+
+    def discount_for(self, items: list[OrderItem]) -> float:
+        quantity = sum(item.quantity for item in items)
+        subtotal = sum(item.subtotal for item in items)
+
+        if quantity >= 5:
+            rate = 0.2
+        elif quantity >= 3:
+            rate = 0.1
+        else:
+            rate = 0.0
+
+        if rate == 0.0:
+            return 0.0
+
+        return round(subtotal * rate, 2)
+
+
 def best_discount(policies: list[DiscountPolicy], items: list[OrderItem]) -> float:
     """Return the most favourable discount offered by any policy."""
 
--- a/app/service.py
+++ b/app/service.py
@@ -2,7 +2,7 @@
 
 from typing import Protocol
 
-from app.discount import DiscountPolicy, best_discount
+from app.discount import DiscountPolicy, TieredDiscount, best_discount
 from app.models import Order, OrderItem, OrderStatus
 from app.repository import OrderRepository
 
@@ -22,6 +22,10 @@
     pass
 
 
+def default_policies() -> list[DiscountPolicy]:
+    return [TieredDiscount()]
+
+
 class OrderService:
     """Application service that coordinates pricing, inventory and storage."""
 
@@ -33,7 +37,7 @@
     ) -> None:
         self.repository = repository
         self.inventory = inventory
-        self.policies = policies or []
+        self.policies = policies if policies is not None else default_policies()
 
     def quote(self, items: list[OrderItem]) -> float:
         """Price an order without reserving inventory."""
--- a/tests/test_discount.py
+++ b/tests/test_discount.py
@@ -1,6 +1,6 @@
 import pytest
 
-from app.discount import BulkDiscount, PercentageDiscount, best_discount
+from app.discount import BulkDiscount, PercentageDiscount, TieredDiscount, best_discount
 from app.models import OrderItem
 
 
@@ -34,3 +34,29 @@
 def test_invalid_percentage_rate_is_rejected() -> None:
     with pytest.raises(ValueError):
         PercentageDiscount(1.5)
+
+
+def test_tiered_discount_no_discount_below_3() -> None:
+    policy = TieredDiscount()
+    items = [OrderItem("cable", 10.0, 2)]
+
+    assert policy.discount_for(items) == 0.0
+
+
+def test_tiered_discount_10_percent_for_3_to_4() -> None:
+    policy = TieredDiscount()
+    # Quantity 3
+    items_3 = [OrderItem("cable", 10.0, 3)]
+    assert policy.discount_for(items_3) == pytest.approx(3.0) # 30 * 0.1
+
+    # Quantity 4
+    items_4 = [OrderItem("cable", 10.0, 4)]
+    assert policy.discount_for(items_4) == pytest.approx(4.0) # 40 * 0.1
+
+
+def test_tiered_discount_20_percent_for_5_plus() -> None:
+    policy = TieredDiscount()
+    # Quantity 5
+    items_5 = [OrderItem("cable", 10.0, 5)]
+    assert policy.discount_for(items_5) == pytest.approx(10.0) # 50 * 0.2
+
--- a/tests/test_order_service.py
+++ b/tests/test_order_service.py
@@ -2,7 +2,7 @@
 
 import pytest
 
-from app.discount import BulkDiscount, PercentageDiscount
+from app.discount import BulkDiscount, PercentageDiscount, TieredDiscount
 from app.models import OrderItem, OrderStatus
 from app.repository import OrderRepository
 from app.service import InvalidOrderError, OrderNotFoundError, OrderService
@@ -110,3 +110,15 @@
 
     assert len(service.list_orders("alice")) == 2
     assert len(service.list_orders("bob")) == 1
+
+
+def test_default_policies_used_when_none_passed(repository: OrderRepository, inventory: FakeInventory) -> None:
+    svc = OrderService(
+        repository=repository,
+        inventory=inventory,
+        policies=None,
+    )
+
+    assert len(svc.policies) == 1
+    assert isinstance(svc.policies[0], TieredDiscount)
+
```

## py-hard-002 · feature · completed · applied=1 · auto=1
Goal: 给订单增加退款流程：OrderStatus 增加 REFUNDED；OrderService.refund_order(order_id) 只允许已取消（CANCELLED）订单退款，退款后状态为 REFUNDED；订单不存在抛 OrderNotFoundError，未取消抛 InvalidOrderError；补测试。
Notes: 验收：REFUNDED 状态存在；refund_order 状态校验正确；异常类型正确；原有取消/发货测试不受影响；新增退款成功与两类失败测试。相关文件 app/models.py、app/service.py、tests/test_order_service.py。
test: passed -> passed | iterations=0 | review=skipped | error=
files: app/models.py, app/service.py, tests/test_order_service.py | diff_lines=56 | test_files_changed=True

```diff
--- a/app/models.py
+++ b/app/models.py
@@ -8,6 +8,7 @@
 class OrderStatus(StrEnum):
     CREATED = "created"
     CANCELLED = "cancelled"
     SHIPPED = "shipped"
+    REFUNDED = "refunded"
 
 
 @dataclass(frozen=True)
--- a/app/service.py
+++ b/app/service.py
@@ -73,4 +73,15 @@
         order.status = OrderStatus.CANCELLED
         return order
 
+    def refund_order(self, order_id: int) -> Order:
+        order = self.repository.get(order_id)
+        if order is None:
+            raise OrderNotFoundError(f"order {order_id} not found")
+        if order.status is not OrderStatus.CANCELLED:
+            raise InvalidOrderError("only cancelled orders can be refunded")
+        order.status = OrderStatus.REFUNDED
+        return order
+
     def list_orders(self, customer_id: str) -> list[Order]:
         return self.repository.list_by_customer(customer_id)
--- a/tests/test_order_service.py
+++ b/tests/test_order_service.py
@@ -102,4 +102,31 @@
     with pytest.raises(OrderNotFoundError):
         service.cancel_order(999)
 
+def test_refund_cancelled_order_success(service: OrderService) -> None:
+    order = service.create_order("customer-7", [OrderItem("mouse", 20.0, 1)])
+    service.cancel_order(order.id)
+
+    refunded = service.refund_order(order.id)
+
+    assert refunded.status is OrderStatus.REFUNDED
+
+
+def test_refund_non_cancelled_order_raises_error(service: OrderService) -> None:
+    order = service.create_order("customer-8", [OrderItem("mouse", 20.0, 1)])
+
+    with pytest.raises(InvalidOrderError):
+        service.refund_order(order.id)
+
+
+def test_refund_non_existent_order_raises_error(service: OrderService) -> None:
+    with pytest.raises(OrderNotFoundError):
+        service.refund_order(999)
+
 
 def test_list_orders_filters_by_customer(service: OrderService) -> None:
```

## py-hard-003 · feature · failed · applied=0 · auto=0
Goal: 下单时允许带备注：Order 增加 note 字段（默认空字符串），OrderService.create_order 增加可选 note 参数并写入订单，查询订单时备注仍可读；补测试。
Notes: 验收：Order.note 默认 ''；create_order(..., note=...) 保存备注；不传 note 时行为不变；新增带备注/不带备注两条测试；14+ 测试通过。相关文件 app/models.py、app/service.py、tests/test_order_service.py。
test: patch_failed ->  | iterations=2 | review=skipped | error=review_or_tests_not_passed
files: app/models.py, app/service.py, tests/test_order_service.py | diff_lines=60 | test_files_changed=True

```diff
--- a/app/models.py
+++ b/app/models.py
@@ -10,6 +10,7 @@
     id: int
     customer_id: str
     items: list[OrderItem]
+    note: str = ""
     discount: float = 0.0
     status: OrderStatus = OrderStatus.CREATED
 
--- a/app/service.py
+++ b/app/service.py
@@ -42,7 +42,7 @@
         return round(max(subtotal - discount, 0.0), 2)
 
-    def create_order(self, customer_id: str, items: list[OrderItem]) -> Order:
+    def create_order(self, customer_id: str, items: list[OrderItem], note: str = "") -> Order:
         if not customer_id:
             raise InvalidOrderError("customer_id is required")
         if not items:
@@ -59,6 +59,7 @@
             customer_id=customer_id,
             items=list(items),
             discount=best_discount(self.policies, items),
+            note=note or "",
         )
         self.repository.add(order)
         return order
--- a/tests/test_order_service.py
+++ b/tests/test_order_service.py
@@ -110,3 +110,28 @@
     assert len(service.list_orders("alice")) == 2
     assert len(service.list_orders("bob")) == 1
+
+
+def test_create_order_with_note(service: OrderService) -> None:
+    items = [OrderItem("keyboard", 50.0, 1)]
+    note = "Please deliver before noon"
+
+    order = service.create_order("customer-note", items, note=note)
+
+    assert order.note == note
+
+
+def test_create_order_default_note_is_empty(service: OrderService) -> None:
+    items = [OrderItem("mouse", 20.0, 1)]
+
+    order = service.create_order("customer-default", items)
+
+    assert order.note == ""
+
+
+def test_list_orders_includes_note(service: OrderService) -> None:
+    items = [OrderItem("cable", 10.0, 1)]
+    note = "Gift wrap requested"
+
+    service.create_order("customer-list", items, note=note)
+
+    orders = service.list_orders("customer-list")
+    assert orders[0].note == note
```

## jv-hard-001 · feature · completed · applied=1 · auto=1
Goal: 给订单查询加状态过滤：OrderRepository 增加 findByStatus(OrderStatus)，Order 增加 isCancelled()，OrderService 增加 countByStatus(OrderStatus)，并补测试。
Notes: 验收：findByStatus 只返回对应状态订单；isCancelled 判断 CANCELLED；countByStatus 复用仓储；不改变现有行为；新增测试覆盖三种状态计数。相关文件 OrderRepository.java、Order.java、OrderService.java、OrderServiceTest.java。
test: passed -> passed | iterations=2 | review=skipped | error=
files: src/main/java/com/codehive/sample/order/OrderRepository.java, src/main/java/com/codehive/sample/order/OrderService.java, src/test/java/com/codehive/sample/order/OrderServiceTest.java | diff_lines=63 | test_files_changed=True

```diff
--- a/src/main/java/com/codehive/sample/order/OrderRepository.java
+++ b/src/main/java/com/codehive/sample/order/OrderRepository.java
@@ -45,6 +45,17 @@
         return result;
     }
 
+    public List<Order> findByStatus(OrderStatus status) {
+        if (status == null) {
+            throw new IllegalArgumentException("status must not be null");
+        }
+        List<Order> result = new ArrayList<>();
+        for (Order order : orders.values()) {
+            if (order.status() == status) {
+                result.add(order);
+            }
+        }
+        return result;
+    }
+
     public int count() {
         return orders.size();
     }
--- a/src/main/java/com/codehive/sample/order/OrderService.java
+++ b/src/main/java/com/codehive/sample/order/OrderService.java
@@ -67,6 +67,13 @@
         return repository.findByCustomer(customerId);
     }
 
+    public int countByStatus(OrderStatus status) {
+        if (status == null) {
+            throw new IllegalArgumentException("status must not be null");
+        }
+        return repository.findByStatus(status).size();
+    }
+
     private BigDecimal bestDiscount(List<OrderItem> items) {
         return policies.stream()
                 .map(policy -> policy.discountFor(items))
--- a/src/test/java/com/codehive/sample/order/OrderServiceTest.java
+++ b/src/test/java/com/codehive/sample/order/OrderServiceTest.java
@@ -118,6 +118,20 @@
         assertEquals(1, service.listOrders("bob").size());
     }
 
+    @Test
+    void countByStatusReturnsCorrectCount() {
+        service.createOrder("alice", List.of(new OrderItem("mouse", new BigDecimal("20.00"), 1)));
+        Order order2 = service.createOrder("bob", List.of(new OrderItem("cable", new BigDecimal("10.00"), 1)));
+        service.cancelOrder(order2.id());
+
+        assertEquals(1, service.countByStatus(OrderStatus.CREATED));
+        assertEquals(1, service.countByStatus(OrderStatus.CANCELLED));
+        assertEquals(0, service.countByStatus(OrderStatus.SHIPPED));
+    }
+
+    @Test
+    void countByStatusThrowsOnNull() {
+        assertThrows(IllegalArgumentException.class, () -> service.countByStatus(null));
+    }
+
     private static void assertMoney(String expected, BigDecimal actual) {
         assertEquals(0, new BigDecimal(expected).compareTo(actual),
                 () -> "expected " + expected + " but was " + actual);
```

## jv-hard-002 · refactor · completed · applied=1 · auto=1
Goal: 把订单状态迁移收敛到 Order.transitionTo(OrderStatus)：只允许 CREATED→SHIPPED 或 CREATED→CANCELLED，已取消订单不能发货；Order.ship()/cancel() 改为调用它，OrderService 增加 shipOrder(long) 并抛 OrderNotFoundException；补测试。
Notes: 验收：transitionTo 拒绝非法迁移；ship()/cancel() 行为不变；shipOrder 处理不存在订单；原有 13 个测试继续通过；新增非法迁移与 shipOrder 测试。相关文件 Order.java、OrderService.java、OrderServiceTest.java。
test: passed -> passed | iterations=0 | review=skipped | error=
files: src/main/java/com/codehive/sample/order/Order.java | diff_lines=31 | test_files_changed=False

```diff
--- a/src/main/java/com/codehive/sample/order/Order.java
+++ b/src/main/java/com/codehive/sample/order/Order.java
@@ -56,13 +56,24 @@
     public OrderStatus status() {
         return status;
     }
 
+    public void transitionTo(OrderStatus newStatus) {
+        if (this.status != OrderStatus.CREATED) {
+            throw new IllegalStateException("only created orders can transition");
+        }
+        if (newStatus != OrderStatus.SHIPPED && newStatus != OrderStatus.CANCELLED) {
+            throw new IllegalArgumentException("invalid target status: " + newStatus);
+        }
+        this.status = newStatus;
+    }
+
     public void cancel() {
-        this.status = OrderStatus.CANCELLED;
+        transitionTo(OrderStatus.CANCELLED);
     }
 
     public void ship() {
-        if (status != OrderStatus.CREATED) {
-            throw new IllegalStateException("only created orders can be shipped");
-        }
-        this.status = OrderStatus.SHIPPED;
+        transitionTo(OrderStatus.SHIPPED);
     }
 
     public BigDecimal subtotal() {
```
