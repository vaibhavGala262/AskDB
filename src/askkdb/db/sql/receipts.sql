-- Proof that an approved change was applied. It lives next to the business data so
-- that the change and its receipt commit together, or not at all.
CREATE SCHEMA IF NOT EXISTS askkdb;
CREATE TABLE IF NOT EXISTS askkdb.write_receipts (
    approval_id uuid PRIMARY KEY,
    actor       text NOT NULL,
    row_count   integer NOT NULL,
    applied_at  timestamptz NOT NULL DEFAULT now()
);
GRANT USAGE ON SCHEMA askkdb TO askkdb_writer;
GRANT SELECT, INSERT ON askkdb.write_receipts TO askkdb_writer;
