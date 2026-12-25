-- Added once the rows are in: checking them all in one pass is much faster than
-- checking each row as it arrives.
ALTER TABLE order_items
    ADD UNIQUE (order_id, product_id),
    ADD FOREIGN KEY (order_id) REFERENCES orders ON DELETE CASCADE,
    ADD FOREIGN KEY (product_id) REFERENCES products;

CREATE INDEX ON subscriptions (customer_id);
CREATE INDEX ON orders (customer_id);
CREATE INDEX ON orders (completed_at);
CREATE INDEX ON order_items (product_id);
CREATE INDEX ON refunds (order_id);
