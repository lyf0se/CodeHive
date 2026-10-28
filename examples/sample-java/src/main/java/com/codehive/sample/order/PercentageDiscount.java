package com.codehive.sample.order;

import java.math.BigDecimal;
import java.math.RoundingMode;
import java.util.List;

public class PercentageDiscount implements DiscountPolicy {

    private final BigDecimal rate;

    public PercentageDiscount(double rate) {
        if (rate < 0.0 || rate > 1.0) {
            throw new IllegalArgumentException("rate must be between 0 and 1");
        }
        this.rate = BigDecimal.valueOf(rate);
    }

    @Override
    public BigDecimal discountFor(List<OrderItem> items) {
        BigDecimal subtotal = items.stream()
                .map(OrderItem::subtotal)
                .reduce(BigDecimal.ZERO, BigDecimal::add);
        return subtotal.multiply(rate).setScale(2, RoundingMode.HALF_UP);
    }
}
