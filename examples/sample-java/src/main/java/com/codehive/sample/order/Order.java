package com.codehive.sample.order;

import java.math.BigDecimal;
import java.time.Instant;
import java.util.List;

/**
 * Order aggregate. Totals are derived from the line items and the discount
 * computed by {@link OrderService}.
 */
public final class Order {

    private final long id;
    private final String customerId;
    private final List<OrderItem> items;
    private final BigDecimal discount;
    private final Instant createdAt;
    private OrderStatus status;

    public Order(long id, String customerId, List<OrderItem> items, BigDecimal discount) {
        if (customerId == null || customerId.isBlank()) {
            throw new IllegalArgumentException("customerId must not be blank");
        }
        if (items == null || items.isEmpty()) {
            throw new IllegalArgumentException("an order needs at least one item");
        }
        this.id = id;
        this.customerId = customerId;
        this.items = List.copyOf(items);
        this.discount = discount == null ? BigDecimal.ZERO : discount;
        this.createdAt = Instant.now();
        this.status = OrderStatus.CREATED;
    }

    public long id() {
        return id;
    }

    public String customerId() {
        return customerId;
    }

    public List<OrderItem> items() {
        return items;
    }

    public BigDecimal discount() {
        return discount;
    }

    public Instant createdAt() {
        return createdAt;
    }

    public OrderStatus status() {
        return status;
    }

    public void cancel() {
        this.status = OrderStatus.CANCELLED;
    }

    public void ship() {
        if (status != OrderStatus.CREATED) {
            throw new IllegalStateException("only created orders can be shipped");
        }
        this.status = OrderStatus.SHIPPED;
    }

    public BigDecimal subtotal() {
        return items.stream()
                .map(OrderItem::subtotal)
                .reduce(BigDecimal.ZERO, BigDecimal::add)
                .setScale(2, java.math.RoundingMode.HALF_UP);
    }

    public BigDecimal total() {
        BigDecimal value = subtotal().subtract(discount);
        return value.signum() < 0 ? BigDecimal.ZERO.setScale(2) : value.setScale(2, java.math.RoundingMode.HALF_UP);
    }
}
