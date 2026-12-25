#!/bin/sh
# Runs once, when the data volume is first created.
# One role per job, so that a leaked or misused credential can do only that job.
set -eu

psql -v ON_ERROR_STOP=1 -U postgres -d postgres \
  -v owner_pw="$ASKKDB_OWNER_PASSWORD" \
  -v reader_pw="$ASKKDB_READER_PASSWORD" \
  -v writer_pw="$ASKKDB_WRITER_PASSWORD" \
  -v control_pw="$ASKKDB_CONTROL_PASSWORD" <<'SQL'
CREATE ROLE askkdb_owner   LOGIN PASSWORD :'owner_pw'   NOSUPERUSER NOCREATEDB NOCREATEROLE;
CREATE ROLE askkdb_reader  LOGIN PASSWORD :'reader_pw'  NOSUPERUSER NOCREATEDB NOCREATEROLE;
CREATE ROLE askkdb_writer  LOGIN PASSWORD :'writer_pw'  NOSUPERUSER NOCREATEDB NOCREATEROLE;
CREATE ROLE askkdb_control LOGIN PASSWORD :'control_pw' NOSUPERUSER NOCREATEDB NOCREATEROLE;

-- Hard limits for the logins that run generated SQL. temp_file_limit can only be
-- changed by a superuser, so not even injected SQL could raise it.
ALTER ROLE askkdb_reader CONNECTION LIMIT 20;
ALTER ROLE askkdb_writer CONNECTION LIMIT 5;
ALTER ROLE askkdb_reader SET temp_file_limit = '64MB';
ALTER ROLE askkdb_writer SET temp_file_limit = '64MB';

-- Business data.
CREATE DATABASE askkdb_target OWNER askkdb_owner;
REVOKE CONNECT ON DATABASE askkdb_target FROM PUBLIC;
GRANT CONNECT ON DATABASE askkdb_target TO askkdb_reader, askkdb_writer;

-- The agent's own state: checkpoints, approvals, traces. The query roles
-- cannot even connect here, so generated SQL can never read it.
CREATE DATABASE askkdb_control OWNER askkdb_control;
REVOKE CONNECT ON DATABASE askkdb_control FROM PUBLIC;
SQL

# A separate pair for each parallel test worker, so tests can commit and reset freely.
for worker in gw0 gw1 gw2 gw3; do
  psql -v ON_ERROR_STOP=1 -U postgres -d postgres <<SQL
CREATE DATABASE askkdb_test_$worker OWNER askkdb_owner;
CREATE DATABASE askkdb_control_test_$worker OWNER askkdb_control;
REVOKE CONNECT ON DATABASE askkdb_test_$worker, askkdb_control_test_$worker FROM PUBLIC;
GRANT CONNECT ON DATABASE askkdb_test_$worker TO askkdb_reader, askkdb_writer;
SQL
done
