from collections.abc import Generator
from pathlib import Path

from alembic import command as alembic_command
from alembic.config import Config as AlembicConfig
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import settings

PROJECT_ROOT = Path(__file__).resolve().parents[1]

# check_same_thread only matters for SQLite; ignored by Postgres.
connect_args = {"check_same_thread": False} if settings.database_url.startswith("sqlite") else {}
engine = create_engine(settings.database_url, connect_args=connect_args, future=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)


class Base(DeclarativeBase):
    pass


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _is_sqlite_url(database_url: str) -> bool:
    return database_url.startswith("sqlite")


def _alembic_config(database_url: str) -> AlembicConfig:
    cfg = AlembicConfig(str(PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(PROJECT_ROOT / "migrations"))
    cfg.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    return cfg


def _engine_database_url() -> str:
    return engine.url.render_as_string(hide_password=False)


def init_db() -> None:
    # Import models so they register on Base.metadata before create_all.
    from app import models  # noqa: F401

    database_url = _engine_database_url()
    if settings.app_env == "production" and _is_sqlite_url(database_url):
        raise RuntimeError("SQLite is not allowed for production app_env; configure DATABASE_URL for PostgreSQL")

    if _is_sqlite_url(database_url):
        Base.metadata.create_all(bind=engine)
        _ensure_sqlite_fast_path_columns()
        return

    alembic_command.upgrade(_alembic_config(database_url), "head")


def _ensure_sqlite_fast_path_columns() -> None:
    inspector = inspect(engine)
    if "entity_resolution_candidate" not in inspector.get_table_names():
        return
    columns = {column["name"] for column in inspector.get_columns("entity_resolution_candidate")}
    statements = _sqlite_fast_path_column_statements(columns)
    if not statements:
        return
    with engine.begin() as conn:
        for statement in statements:
            conn.execute(text(statement))


def _sqlite_fast_path_column_statements(columns: set[str]) -> list[str]:
    statements = []
    if "relation" not in columns:
        statements.append(
            "ALTER TABLE entity_resolution_candidate "
            "ADD COLUMN relation VARCHAR(32) NOT NULL DEFAULT 'possibly_same_as' "
            "CHECK (relation IN ('same_as', 'possibly_same_as', 'conflicts_with', 'supersedes'))"
        )
    if "features" not in columns:
        statements.append("ALTER TABLE entity_resolution_candidate ADD COLUMN features JSON NOT NULL DEFAULT '{}'")
    if "evidence" not in columns:
        statements.append("ALTER TABLE entity_resolution_candidate ADD COLUMN evidence JSON NOT NULL DEFAULT '{}'")
    if "score_band" not in columns:
        statements.append(
            "ALTER TABLE entity_resolution_candidate "
            "ADD COLUMN score_band VARCHAR(32) NOT NULL DEFAULT 'review' "
            "CHECK (score_band IN ('auto', 'review', 'reject'))"
        )
    return statements
