package com.codehive.sample.order;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.math.BigDecimal;
import java.util.ArrayList;
import java.util.List;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

class OrderServiceTest {

    private OrderRepository repository;
    private RecordingInventory inventory;
    private OrderService service;

    @BeforeEach
    void setUp() {
        repository = new OrderRepository();
        inventory = new RecordingInventory();
        service = new OrderService(
                repository,
                inventory,
                List.of(new PercentageDiscount(0.1), new BulkDiscount(5, 0.2)));
    }

    @Test
    void createOrderPersistsAndPrices() {
        Order order = service.createOrder(
                "customer-1",
                List.of(new OrderItem("keyboard", new BigDecimal("50.00"), 2)));

        assertEquals(1, order.id());
        assertEquals(OrderStatus.CREATED, order.status());
        assertMoney("10.00", order.discount());
        assertMoney("90.00", order.total());
        assertEquals(1, repository.count());
    }

    @Test
    void bulkDiscountAppliesToLargeOrders() {
        Order order = service.createOrder(
                "customer-2",
                List.of(
                        new OrderItem("cable", new BigDecimal("10.00"), 3),
                        new OrderItem("adapter", new BigDecimal("10.00"), 3)));

        assertMoney("60.00", order.subtotal());
        assertMoney("12.00", order.discount());
        assertMoney("48.00", order.total());
    }

    @Test
    void quoteDoesNotReserveInventory() {
        BigDecimal price = service.quote(List.of(new OrderItem("keyboard", new BigDecimal("50.00"), 2)));

        assertMoney("90.00", price);
        assertTrue(inventory.reservations.isEmpty());
    }

    @Test
    void createOrderFailsWhenInventoryIsShort() {
        inventory.available = false;

        assertThrows(
                InvalidOrderException.class,
                () -> service.createOrder(
                        "customer-3",
                        List.of(new OrderItem("keyboard", new BigDecimal("50.00"), 1))));
        assertEquals(0, repository.count());
    }

    @Test
    void createOrderRejectsEmptyItems() {
        assertThrows(InvalidOrderException.class, () -> service.createOrder("customer-4", List.of()));
    }

    @Test
    void cancelCreatedOrder() {
        Order order = service.createOrder(
                "customer-5",
                List.of(new OrderItem("mouse", new BigDecimal("20.00"), 1)));

        Order cancelled = service.cancelOrder(order.id());

        assertEquals(OrderStatus.CANCELLED, cancelled.status());
    }

    @Test
    void cannotCancelShippedOrder() {
        Order order = service.createOrder(
                "customer-6",
                List.of(new OrderItem("mouse", new BigDecimal("20.00"), 1)));
        order.ship();

        assertThrows(
                InvalidOrderException.class,
                () -> service.cancelOrder(order.id()));
    }

    @Test
    void cancelUnknownOrderRaises() {
        assertThrows(OrderNotFoundException.class, () -> service.cancelOrder(999));
    }

    @Test
    void listOrdersFiltersByCustomer() {
        service.createOrder("alice", List.of(new OrderItem("mouse", new BigDecimal("20.00"), 1)));
        service.createOrder("bob", List.of(new OrderItem("mouse", new BigDecimal("20.00"), 1)));
        service.createOrder("alice", List.of(new OrderItem("cable", new BigDecimal("10.00"), 1)));

        assertEquals(2, service.listOrders("alice").size());
        assertEquals(1, service.listOrders("bob").size());
    }

    private static void assertMoney(String expected, BigDecimal actual) {
        assertEquals(0, new BigDecimal(expected).compareTo(actual),
                () -> "expected " + expected + " but was " + actual);
    }

    private static final class RecordingInventory implements InventoryClient {

        private boolean available = true;
        private final List<String> reservations = new ArrayList<>();

        @Override
        public boolean reserve(String sku, int quantity) {
            reservations.add(sku + ":" + quantity);
            return available;
        }
    }
}
