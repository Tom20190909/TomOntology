from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_github_actions_runs_check_and_alembic_dry_run() -> None:
    workflow = REPO_ROOT / ".github" / "workflows" / "ci.yml"
    assert workflow.exists()

    text = workflow.read_text(encoding="utf-8")
    assert "make check" in text
    assert "make alembic-dry-run" in text
    assert "python-version: '3.12'" in text


def test_github_actions_defines_deployment_readiness_matrix() -> None:
    workflow = REPO_ROOT / ".github" / "workflows" / "ci.yml"
    text = workflow.read_text(encoding="utf-8")

    assert "strategy:" in text
    assert "matrix:" in text
    assert "sqlite-fast-path" in text
    assert "postgres-migration-dry-run" in text
    assert "sqlite-migration-up-down" in text
    assert "APP_ENV: local" in text
    assert "alembic upgrade head" in text
    assert "alembic downgrade base" in text


def test_makefile_exposes_alembic_dry_run() -> None:
    makefile = REPO_ROOT / "ontology-platform" / "Makefile"
    text = makefile.read_text(encoding="utf-8")

    assert "alembic-dry-run:" in text
    assert "postgresql+psycopg://" in text
    assert "-x database_url=" in text
    assert "upgrade head --sql" in text


def test_makefile_exposes_opt_in_postgres_check() -> None:
    makefile = REPO_ROOT / "ontology-platform" / "Makefile"
    text = makefile.read_text(encoding="utf-8")

    assert "postgres-check:" in text
    assert "POSTGRES_CHECK_DATABASE_URL" in text
    assert "POSTGRES_MIGRATION_DATABASE_URL" in text
    assert "scripts/postgres_check.py" in text


def test_readme_documents_opt_in_postgres_check() -> None:
    readme = REPO_ROOT / "ontology-platform" / "README.md"
    text = readme.read_text(encoding="utf-8")

    assert "make postgres-check" in text
    assert "POSTGRES_CHECK_DATABASE_URL" in text
    assert "POSTGRES_MIGRATION_DATABASE_URL" in text
    assert "not part of `make check`" in text


def test_readme_documents_deployment_readiness_matrix() -> None:
    readme = REPO_ROOT / "ontology-platform" / "README.md"
    text = readme.read_text(encoding="utf-8")

    assert "Deployment Readiness Matrix" in text
    assert "SQLite fast path" in text
    assert "PostgreSQL migration dry-run" in text
    assert "SQLite migration up/down" in text
    assert "APP_ENV=production" in text
    assert "DATABASE_URL=postgresql+psycopg://" in text
    assert "POSTGRES_CHECK_DATABASE_URL" in text
    assert "make check" in text
    assert "make alembic-dry-run" in text
    assert "alembic upgrade head" in text
    assert "alembic downgrade base" in text
