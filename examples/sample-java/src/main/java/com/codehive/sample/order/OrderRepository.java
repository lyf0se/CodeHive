package com.codehive.sample.order;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;

/**
 * In-memory repository for the demo. A production implementation would use a
 * database and a sequence for identifiers.
 */
public class OrderRepository {

    private final Map<Long, Order> orders = new HashMap<>();
    private long nextId = 1;

    /**
     * Intentional demo flaw: read-then-increment is not atomic, so concurrent
     * callers can receive the same identifier.
     */
    public long nextId() {
        long id = nextId;
        nextId++;
        return id;
    }

    public void add(Order order) {
        orders.put(order.id(), order);
    }

    public Optional<Order> find(long orderId) {
        return Optional.ofNullable(orders.get(orderId));
    }

    public List<Order> findByCustomer(String customerId) {
        List<Order> result = new ArrayList<>();
        for (Order order : orders.values()) {
            if (order.customerId().equals(customerId)) {
                result.add(order);
            }
        }
        return result;
    }

    public int count() {
        return orders.size();
    }
}
