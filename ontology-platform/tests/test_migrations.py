from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _alembic_config(database_url: str) -> Config:
    cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(PROJECT_ROOT / "migrations"))
    cfg.set_main_option("sqlalchemy.url", database_url)
    return cfg


def test_initial_migration_upgrades_and_downgrades_on_sqlite(tmp_path: Path) -> None:
    database_url = f"sqlite:///{tmp_path / 'migration.db'}"
    cfg = _alembic_config(database_url)

    command.upgrade(cfg, "head")

    engine = create_engine(database_url)
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    assert {
        "ontology_package",
        "object_type",
        "property_type",
        "link_type",
        "action_type",
        "policy_binding",
        "obj",
        "obj_link",
        "edit_log",
        "audit_log",
        "outbox",
    } <= tables

    obj_columns = {column["name"] for column in inspector.get_columns("obj")}
    assert {"valid_time", "system_time"} <= obj_columns

    edit_indexes = inspector.get_indexes("edit_log")
    assert any(index["unique"] and "idempotency" in index["name"] for index in edit_indexes)

    command.downgrade(cfg, "base")
    inspector = inspect(engine)
    assert "obj" not in inspector.get_table_names()


def test_initial_migration_renders_postgres_offline_sql(capsys) -> None:
    cfg = _alembic_config("postgresql+psycopg://ontology:ontology@localhost:5432/ontology")

    command.upgrade(cfg, "head", sql=True)

    rendered = capsys.readouterr().out
    assert "id BIGSERIAL NOT NULL" in rendered
    assert "CREATE INDEX ix_obj_properties_gin ON obj USING gin" in rendered
    assert "CREATE UNIQUE INDEX uq_edit_log_idempotency_key" in rendered
    assert "ALTER TABLE obj ENABLE ROW LEVEL SECURITY" in rendered
    assert "current_setting('app.clearance', true)" in rendered
    assert "REVOKE UPDATE, DELETE ON audit_log FROM PUBLIC" in rendered


def test_initial_migration_contains_postgres_production_ddl() -> None:
    versions = sorted((PROJECT_ROOT / "migrations" / "versions").glob("*.py"))
    assert len(versions) == 1
    migration_sql = versions[0].read_text(encoding="utf-8")

    assert 'postgresql_using="gin"' in migration_sql
    assert "ALTER TABLE obj ENABLE ROW LEVEL SECURITY" in migration_sql
    assert "CREATE POLICY obj_visibility" in migration_sql
    assert "REVOKE UPDATE, DELETE ON audit_log" in migration_sql
