import pytest
from scripts import postgres_check


def test_postgres_check_requires_explicit_database_url(monkeypatch) -> None:
    monkeypatch.delenv("POSTGRES_CHECK_DATABASE_URL", raising=False)

    with pytest.raises(RuntimeError, match="POSTGRES_CHECK_DATABASE_URL is required"):
        postgres_check.database_url_from_env()


def test_postgres_check_rejects_sqlite_database_url(monkeypatch) -> None:
    monkeypatch.setenv("POSTGRES_CHECK_DATABASE_URL", "sqlite:///local.db")

    with pytest.raises(RuntimeError, match="requires a PostgreSQL URL"):
        postgres_check.database_url_from_env()
