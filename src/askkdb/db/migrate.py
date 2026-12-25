"""Bring the control database up to date."""

from importlib import resources

import psycopg
from langgraph.checkpoint.postgres import PostgresSaver

from askkdb.config import DbRole, Settings


def migrate(settings: Settings) -> list[str]:
    """Apply missing migrations in order and return their names. Safe to run every time.

    Everything happens in one transaction behind a lock, so two servers starting together
    cannot apply the same file twice, and a failed migration leaves nothing half done.
    """
    folder = resources.files("askkdb.db.sql").joinpath("migrations")
    files = sorted((f for f in folder.iterdir() if f.name.endswith(".sql")), key=lambda f: f.name)
    applied = []
    conninfo = settings.conninfo(DbRole.CONTROL)
    with psycopg.connect(conninfo) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('askkdb.migrate'))")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations"
            " (name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
        )
        done = {name for (name,) in conn.execute("SELECT name FROM schema_migrations")}
        for file in files:
            if file.name not in done:
                conn.execute(file.read_bytes())
                conn.execute("INSERT INTO schema_migrations (name) VALUES (%s)", [file.name])
                applied.append(file.name)
    # LangGraph keeps its own tables and its own migrations.
    with (
        psycopg.connect(conninfo, autocommit=True) as lock,
        PostgresSaver.from_conn_string(conninfo) as saver,
    ):
        lock.execute("SELECT pg_advisory_lock(hashtext('askkdb.migrate'))")
        saver.setup()
    return applied
