package com.codehive.sample.order;

import java.math.BigDecimal;
import java.math.RoundingMode;
import java.util.List;

/**
 * Applies a discount only when the total quantity reaches the threshold.
 */
public class BulkDiscount implements DiscountPolicy {

    private final int threshold;
    private final BigDecimal rate;

    public BulkDiscount(int threshold, double rate) {
        if (threshold <= 0) {
            throw new IllegalArgumentException("threshold must be positive");
        }
        if (rate < 0.0 || rate > 1.0) {
            throw new IllegalArgumentException("rate must be between 0 and 1");
        }
        this.threshold = threshold;
        this.rate = BigDecimal.valueOf(rate);
    }

    @Override
    public BigDecimal discountFor(List<OrderItem> items) {
        int quantity = items.stream().mapToInt(OrderItem::quantity).sum();
        if (quantity < threshold) {
            return BigDecimal.ZERO.setScale(2);
        }
        BigDecimal subtotal = items.stream()
                .map(OrderItem::subtotal)
                .reduce(BigDecimal.ZERO, BigDecimal::add);
        return subtotal.multiply(rate).setScale(2, RoundingMode.HALF_UP);
    }
}
