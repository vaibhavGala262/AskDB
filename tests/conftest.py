import psycopg
import pytest

from askkdb.config import DbRole, Settings
from askkdb.db.seed import reset_database


@pytest.fixture(scope="session")
def settings() -> Settings:
    """Same credentials as local development, but pointed at the test databases."""
    return Settings(target_db="askkdb_test", control_db="askkdb_control_test")


@pytest.fixture(scope="session")
def seeded(settings: Settings) -> Settings:
    try:
        reset_database(settings.conninfo(DbRole.OWNER))
    except psycopg.OperationalError as exc:
        # Fail rather than skip: a silently skipped safety test looks like a pass.
        pytest.fail(f"test database unavailable, run `docker compose up -d --wait`: {exc}")
    return settings
