from __future__ import annotations

import os
import sys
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


def database_url_from_env() -> str:
    database_url = os.environ.get(POSTGRES_CHECK_DATABASE_URL, "").strip()
    if not database_url:
        raise RuntimeError(f"{POSTGRES_CHECK_DATABASE_URL} is required")
    lowered = database_url.lower()
    if lowered.startswith("sqlite") or not lowered.startswith("postgresql"):
        raise RuntimeError(f"{POSTGRES_CHECK_DATABASE_URL} requires a PostgreSQL URL")
    return database_url


def run(database_url: str | None = None) -> None:
    database_url = database_url or database_url_from_env()
    alembic_command.upgrade(_alembic_config(database_url), "head")
    engine = create_engine(database_url, future=True)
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
