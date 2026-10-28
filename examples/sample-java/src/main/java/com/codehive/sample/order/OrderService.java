package com.codehive.sample.order;

import java.math.BigDecimal;
import java.math.RoundingMode;
import java.util.List;

/**
 * Application service that coordinates pricing, inventory and storage.
 */
public class OrderService {

    private final OrderRepository repository;
    private final InventoryClient inventory;
    private final List<DiscountPolicy> policies;

    public OrderService(OrderRepository repository, InventoryClient inventory, List<DiscountPolicy> policies) {
        this.repository = repository;
        this.inventory = inventory;
        this.policies = List.copyOf(policies);
    }

    /**
     * Price an order without reserving inventory.
     */
    public BigDecimal quote(List<OrderItem> items) {
        BigDecimal subtotal = items.stream()
                .map(OrderItem::subtotal)
                .reduce(BigDecimal.ZERO, BigDecimal::add);
        BigDecimal price = subtotal.subtract(bestDiscount(items));
        return price.signum() < 0 ? BigDecimal.ZERO.setScale(2) : price.setScale(2, RoundingMode.HALF_UP);
    }

    public Order createOrder(String customerId, List<OrderItem> items) {
        if (customerId == null || customerId.isBlank()) {
            throw new InvalidOrderException("customerId is required");
        }
        if (items == null || items.isEmpty()) {
            throw new InvalidOrderException("an order needs at least one item");
        }

        // Reserve first, persist later. There is no compensation when the
        // repository write fails: a deliberate demo flaw.
        for (OrderItem item : items) {
            if (!inventory.reserve(item.sku(), item.quantity())) {
                throw new InvalidOrderException("insufficient inventory for " + item.sku());
            }
        }

        Order order = new Order(repository.nextId(), customerId, items, bestDiscount(items));
        repository.add(order);
        return order;
    }

    public Order cancelOrder(long orderId) {
        Order order = repository.find(orderId)
                .orElseThrow(() -> new OrderNotFoundException(orderId));
        if (order.status() == OrderStatus.SHIPPED) {
            throw new InvalidOrderException("shipped orders cannot be cancelled");
        }
        order.cancel();
        return order;
    }

    public List<Order> listOrders(String customerId) {
        return repository.findByCustomer(customerId);
    }

    private BigDecimal bestDiscount(List<OrderItem> items) {
        return policies.stream()
                .map(policy -> policy.discountFor(items))
                .max(BigDecimal::compareTo)
                .orElse(BigDecimal.ZERO);
    }
}
