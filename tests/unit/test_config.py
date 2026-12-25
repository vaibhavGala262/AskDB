import pytest
from pydantic import ValidationError

from askkdb.config import DbRole, Settings


def test_missing_password_stops_startup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ASKKDB_READER_PASSWORD", raising=False)
    with pytest.raises(ValidationError, match="reader_password"):
        Settings(_env_file=None, owner_password="a", writer_password="b", control_password="c")


def test_secrets_are_not_shown_when_printed() -> None:
    settings = Settings(
        _env_file=None,
        owner_password="s3cret",
        reader_password="s3cret",
        writer_password="s3cret",
        control_password="s3cret",
        gemini_api_key="s3cret",
    )
    assert "s3cret" not in repr(settings)


def test_control_role_uses_the_control_database(settings: Settings) -> None:
    assert f"dbname={settings.control_db}" in settings.conninfo(DbRole.CONTROL)
    assert f"dbname={settings.target_db}" in settings.conninfo(DbRole.READER)
