from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from alembic import command as alembic_command  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.api.deps import USERS  # noqa: E402
from app.core import policy  # noqa: E402
from app.db import _alembic_config  # noqa: E402
from app.seed.access_risk import seed  # noqa: E402

POSTGRES_CHECK_DATABASE_URL = "POSTGRES_CHECK_DATABASE_URL"
POSTGRES_MIGRATION_DATABASE_URL = "POSTGRES_MIGRATION_DATABASE_URL"


@dataclass(frozen=True)
class PostgresCheckUrls:
    migration_url: str
    runtime_url: str


def _postgres_url_from_env(var_name: str, *, required: bool = True) -> str:
    database_url = os.environ.get(var_name, "").strip()
    if not database_url:
        if required:
            raise RuntimeError(f"{var_name} is required")
        return ""
    lowered = database_url.lower()
    if lowered.startswith("sqlite") or not lowered.startswith("postgresql"):
        raise RuntimeError(f"{var_name} requires a PostgreSQL URL")
    return database_url


def database_url_from_env() -> str:
    return _postgres_url_from_env(POSTGRES_CHECK_DATABASE_URL)


def database_urls_from_env() -> PostgresCheckUrls:
    runtime_url = database_url_from_env()
    migration_url = _postgres_url_from_env(POSTGRES_MIGRATION_DATABASE_URL, required=False) or runtime_url
    return PostgresCheckUrls(migration_url=migration_url, runtime_url=runtime_url)


def run(database_url: str | None = None, *, migration_database_url: str | None = None) -> None:
    if database_url is None:
        urls = database_urls_from_env()
        runtime_url = urls.runtime_url
        migration_url = urls.migration_url
    else:
        runtime_url = database_url
        migration_url = migration_database_url or database_url
    alembic_command.upgrade(_alembic_config(migration_url), "head")
    engine = create_engine(runtime_url, future=True)
    try:
        with Session(engine, future=True) as db:
            seed(db)
            _assert_rls_visibility(db)
    finally:
        engine.dispose()


def _assert_rls_visibility(db: Session) -> None:
    policy.install_database_policy_context(db, USERS["alice"])
    alice_secret_assets = (
        db.execute(
            text("SELECT rid FROM obj WHERE rid = :rid"),
            {"rid": "ri.asset.vault"},
        )
        .scalars()
        .all()
    )
    db.rollback()
    if alice_secret_assets:
        raise RuntimeError("PostgreSQL RLS allowed alice to read a secret asset")

    policy.install_database_policy_context(db, USERS["bob"])
    tenant_key = db.execute(text("SELECT current_setting('app.tenant_key', true)")).scalar_one()
    bob_secret_assets = (
        db.execute(
            text("SELECT rid FROM obj WHERE rid = :rid"),
            {"rid": "ri.asset.vault"},
        )
        .scalars()
        .all()
    )
    db.rollback()
    if tenant_key != USERS["bob"].tenant_id:
        raise RuntimeError("PostgreSQL RLS tenant context was not installed")
    if bob_secret_assets != ["ri.asset.vault"]:
        raise RuntimeError("PostgreSQL RLS blocked bob from reading an authorized secret asset")


def main() -> int:
    try:
        run()
    except Exception as exc:
        print(f"postgres-check failed: {exc}", file=sys.stderr)
        return 1
    print("postgres-check passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
