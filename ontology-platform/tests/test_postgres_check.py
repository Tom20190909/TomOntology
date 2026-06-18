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
