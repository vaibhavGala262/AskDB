-- PostgreSQL is the last line of defence: these hold even if the app has a bug.
GRANT USAGE ON SCHEMA shop TO askkdb_reader, askkdb_writer;
GRANT SELECT ON ALL TABLES IN SCHEMA shop TO askkdb_reader, askkdb_writer;
GRANT INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA shop TO askkdb_writer;
