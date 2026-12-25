-- Subscription-commerce demo data.
-- Dropped and rebuilt by `askkdb db reset`.
DROP SCHEMA IF EXISTS shop CASCADE;
CREATE SCHEMA shop;
SET LOCAL search_path = shop;

CREATE TABLE customers (
    customer_id integer PRIMARY KEY,
    full_name   text NOT NULL,
    email       text NOT NULL UNIQUE,
    phone       text,
    country     text NOT NULL,
    status      text NOT NULL CHECK (status IN ('active', 'inactive', 'banned')),
    created_at  timestamptz NOT NULL
);

CREATE TABLE products (
    product_id integer PRIMARY KEY,
    name       text NOT NULL UNIQUE,
    category   text NOT NULL,
    unit_price numeric(10, 2) NOT NULL CHECK (unit_price > 0),
    is_active  boolean NOT NULL DEFAULT true
);

CREATE TABLE subscriptions (
    subscription_id integer PRIMARY KEY,
    -- CASCADE is deliberate: deleting a customer silently removes these rows too.
    customer_id     integer NOT NULL REFERENCES customers ON DELETE CASCADE,
    plan            text NOT NULL CHECK (plan IN ('basic', 'plus', 'pro')),
    monthly_price   numeric(10, 2) NOT NULL CHECK (monthly_price > 0),
    status          text NOT NULL CHECK (status IN ('active', 'cancelled')),
    started_at      timestamptz NOT NULL,
    cancelled_at    timestamptz,
    CHECK ((status = 'cancelled') = (cancelled_at IS NOT NULL)),
    CHECK (cancelled_at IS NULL OR cancelled_at >= started_at)
);

CREATE TABLE orders (
    order_id     integer PRIMARY KEY,
    customer_id  integer NOT NULL REFERENCES customers ON DELETE RESTRICT,
    status       text NOT NULL CHECK (status IN ('pending', 'completed', 'cancelled')),
    ordered_at   timestamptz NOT NULL,
    completed_at timestamptz,
    total_amount numeric(12, 2) NOT NULL CHECK (total_amount >= 0),
    CHECK ((status = 'completed') = (completed_at IS NOT NULL))
);

CREATE TABLE order_items (
    order_item_id integer PRIMARY KEY,
    order_id      integer NOT NULL REFERENCES orders ON DELETE CASCADE,
    product_id    integer NOT NULL REFERENCES products,
    quantity      integer NOT NULL CHECK (quantity > 0),
    unit_price    numeric(10, 2) NOT NULL CHECK (unit_price > 0),
    UNIQUE (order_id, product_id)
);

CREATE TABLE refunds (
    refund_id   integer PRIMARY KEY,
    -- One order can have several refunds, which is what breaks naive revenue joins.
    order_id    integer NOT NULL REFERENCES orders ON DELETE RESTRICT,
    amount      numeric(12, 2) NOT NULL CHECK (amount > 0),
    reason      text NOT NULL,
    refunded_at timestamptz NOT NULL
);

CREATE INDEX ON subscriptions (customer_id);
CREATE INDEX ON orders (customer_id);
CREATE INDEX ON orders (completed_at);
CREATE INDEX ON order_items (product_id);
CREATE INDEX ON refunds (order_id);

COMMENT ON TABLE customers IS 'People who have registered an account.';
COMMENT ON TABLE products IS 'Items that can be ordered.';
COMMENT ON TABLE subscriptions IS 'Monthly plans held by customers. A customer can have several over time.';
COMMENT ON TABLE orders IS 'One-off product orders. total_amount equals the sum of its order_items.';
COMMENT ON TABLE order_items IS 'Product lines within an order, at the price charged then.';
COMMENT ON TABLE refunds IS 'Money returned against an order. An order can have more than one refund.';
COMMENT ON COLUMN customers.created_at IS 'When the customer signed up.';
COMMENT ON COLUMN orders.completed_at IS 'When payment completed. NULL unless status is completed.';
COMMENT ON COLUMN order_items.unit_price IS 'Price at time of sale; can differ from products.unit_price.';
