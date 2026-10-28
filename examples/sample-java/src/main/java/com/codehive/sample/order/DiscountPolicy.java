package com.codehive.sample.order;

import java.math.BigDecimal;
import java.util.List;

/**
 * A pluggable discount strategy.
 */
public interface DiscountPolicy {

    /**
     * @return the absolute discount for the given line items, never negative
     */
    BigDecimal discountFor(List<OrderItem> items);
}
