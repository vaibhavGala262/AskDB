"""Settings, read once from the environment or a local .env file."""

from datetime import date
from enum import StrEnum
from functools import lru_cache
from typing import Literal
from zoneinfo import ZoneInfo

from psycopg.conninfo import make_conninfo
from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class DbRole(StrEnum):
    """Database logins. Each one can do only its own job."""

    OWNER = "askkdb_owner"
    READER = "askkdb_reader"
    WRITER = "askkdb_writer"
    CONTROL = "askkdb_control"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_prefix="ASKKDB_",
        extra="ignore",
        populate_by_name=True,
        env_ignore_empty=True,
    )

    db_host: str = "127.0.0.1"
    db_port: int = 5433
    target_db: str = "askkdb_target"
    control_db: str = "askkdb_control"

    # No defaults: a missing password should stop startup, not fall back to a guess.
    owner_password: SecretStr
    reader_password: SecretStr
    writer_password: SecretStr
    control_password: SecretStr

    gemini_api_key: SecretStr | None = Field(default=None, validation_alias="GEMINI_API_KEY")
    groq_api_key: SecretStr | None = Field(default=None, validation_alias="GROQ_API_KEY")

    llm_provider: Literal["gemini", "groq", "demo"] = "gemini"
    gemini_model: str = "gemini-3.5-flash-lite"
    groq_model: str = "openai/gpt-oss-120b"
    llm_timeout_s: float = Field(default=30.0, gt=0)
    # Stay under the provider's limits. Check your own account page: they vary by plan.
    gemini_rpm: int = Field(default=10, ge=1)
    groq_rpm: int = Field(default=10, ge=1)
    groq_tpm: int = Field(default=8_000, ge=1)
    demo_latency_s: float = Field(default=0.0, ge=0)
    max_daily_tokens: int = Field(default=200_000, ge=0)

    # Hard ceilings for one question, however the agent loops.
    max_llm_calls: int = Field(default=8, ge=1)
    max_run_tokens: int = Field(default=30_000, ge=1)
    max_run_seconds: float = Field(default=90.0, gt=0)
    max_clarifications: int = Field(default=2, ge=0)
    max_repairs: int = Field(default=2, ge=0)
    max_lookup_rounds: int = Field(default=3, ge=0)
    # Larger schemas are listed by table name, and the model looks up what it needs.
    max_schema_chars: int = Field(default=12_000, ge=0)

    connect_timeout_s: int = Field(default=5, ge=1)
    statement_timeout_ms: int = Field(default=5_000, ge=1)
    lock_timeout_ms: int = Field(default=1_000, ge=1)
    max_rows: int = Field(default=200, ge=1)
    max_result_bytes: int = Field(default=1_000_000, ge=1)
    max_write_rows: int = Field(default=100, ge=1)
    approval_ttl_s: int = Field(default=900, ge=1)
    # In planner units. Ordinary questions on the demo data cost under 500.
    max_plan_cost: float = Field(default=100_000, gt=0)

    # Questions one user may ask per minute through the API.
    user_rpm: int = Field(default=20, ge=1)
    log_level: Literal["debug", "info", "warning", "error"] = "warning"

    # "Today" for relative dates. The demo data is fixed in time, so this is too.
    reference_date: date = date(2026, 7, 1)
    # Where a day starts and ends for phrases like "last month".
    timezone: ZoneInfo = ZoneInfo("UTC")

    def conninfo(self, role: DbRole) -> str:
        password = {
            DbRole.OWNER: self.owner_password,
            DbRole.READER: self.reader_password,
            DbRole.WRITER: self.writer_password,
            DbRole.CONTROL: self.control_password,
        }[role]
        return make_conninfo(
            host=self.db_host,
            port=self.db_port,
            dbname=self.control_db if role is DbRole.CONTROL else self.target_db,
            user=role.value,
            password=password.get_secret_value(),
            connect_timeout=self.connect_timeout_s,
            application_name="askkdb",
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()
