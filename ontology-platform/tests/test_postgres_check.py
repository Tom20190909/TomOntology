import os
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import postgres_check

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_postgres_check_requires_explicit_database_url(monkeypatch) -> None:
    monkeypatch.delenv("POSTGRES_CHECK_DATABASE_URL", raising=False)

    with pytest.raises(RuntimeError, match="POSTGRES_CHECK_DATABASE_URL is required"):
        postgres_check.database_url_from_env()


def test_postgres_check_rejects_sqlite_database_url(monkeypatch) -> None:
    monkeypatch.setenv("POSTGRES_CHECK_DATABASE_URL", "sqlite:///local.db")

    with pytest.raises(RuntimeError, match="requires a PostgreSQL URL"):
        postgres_check.database_url_from_env()


def test_postgres_check_supports_separate_migration_database_url(monkeypatch) -> None:
    runtime_url = "postgresql+psycopg://runtime:runtime@localhost:5432/ontology"
    migration_url = "postgresql+psycopg://owner:owner@localhost:5432/ontology"
    monkeypatch.setenv("POSTGRES_CHECK_DATABASE_URL", runtime_url)
    monkeypatch.setenv("POSTGRES_MIGRATION_DATABASE_URL", migration_url)

    urls = postgres_check.database_urls_from_env()

    assert urls.migration_url == migration_url
    assert urls.runtime_url == runtime_url


def test_postgres_check_rejects_sqlite_migration_database_url(monkeypatch) -> None:
    monkeypatch.setenv("POSTGRES_CHECK_DATABASE_URL", "postgresql+psycopg://runtime@localhost/ontology")
    monkeypatch.setenv("POSTGRES_MIGRATION_DATABASE_URL", "sqlite:///local.db")

    with pytest.raises(RuntimeError, match="POSTGRES_MIGRATION_DATABASE_URL requires a PostgreSQL URL"):
        postgres_check.database_urls_from_env()


def test_postgres_check_script_entrypoint_uses_project_import_path() -> None:
    env = os.environ.copy()
    env.pop("POSTGRES_CHECK_DATABASE_URL", None)

    result = subprocess.run(
        [sys.executable, "scripts/postgres_check.py"],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 1
    assert "POSTGRES_CHECK_DATABASE_URL is required" in result.stderr
    assert "ModuleNotFoundError" not in result.stderr
