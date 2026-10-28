package com.codehive.sample.order;

/**
 * Port for the remote inventory service.
 */
public interface InventoryClient {

    /**
     * Reserve stock for a SKU.
     *
     * @return {@code true} when the reservation succeeded
     */
    boolean reserve(String sku, int quantity);
}
