-- PostgreSQL is the last line of defence: these hold even if the app has a bug.
GRANT USAGE ON SCHEMA shop TO askkdb_reader, askkdb_writer;

GRANT SELECT ON products, subscriptions, orders, order_items, refunds
    TO askkdb_reader, askkdb_writer;

-- Contact details are private: no role that runs generated SQL can read them.
-- The app discovers private columns from these grants, so this is the only list.
GRANT SELECT (customer_id, full_name, country, status, created_at) ON customers
    TO askkdb_reader, askkdb_writer;

GRANT INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA shop TO askkdb_writer;
