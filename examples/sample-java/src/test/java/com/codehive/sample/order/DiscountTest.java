package com.codehive.sample.order;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;

import java.math.BigDecimal;
import java.util.List;
import org.junit.jupiter.api.Test;

class DiscountTest {

    @Test
    void percentageDiscountAppliesToSubtotal() {
        DiscountPolicy policy = new PercentageDiscount(0.1);
        List<OrderItem> items = List.of(
                new OrderItem("keyboard", new BigDecimal("80.00"), 2),
                new OrderItem("mouse", new BigDecimal("20.00"), 1));

        assertMoney("18.00", policy.discountFor(items));
    }

    @Test
    void bulkDiscountRequiresThreshold() {
        DiscountPolicy policy = new BulkDiscount(5, 0.2);

        assertMoney("0.00", policy.discountFor(List.of(new OrderItem("cable", new BigDecimal("10.00"), 2))));
    }

    @Test
    void bulkDiscountUsesTotalQuantity() {
        DiscountPolicy policy = new BulkDiscount(5, 0.2);
        List<OrderItem> items = List.of(
                new OrderItem("cable", new BigDecimal("10.00"), 3),
                new OrderItem("adapter", new BigDecimal("15.00"), 3));

        assertMoney("15.00", policy.discountFor(items));
    }

    @Test
    void invalidRateIsRejected() {
        assertThrows(IllegalArgumentException.class, () -> new PercentageDiscount(1.5));
        assertThrows(IllegalArgumentException.class, () -> new BulkDiscount(0, 0.1));
    }

    private static void assertMoney(String expected, BigDecimal actual) {
        assertEquals(0, new BigDecimal(expected).compareTo(actual),
                () -> "expected " + expected + " but was " + actual);
    }
}
