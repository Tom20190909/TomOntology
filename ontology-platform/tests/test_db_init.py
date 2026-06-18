from __future__ import annotations

from unittest.mock import Mock

import pytest
from sqlalchemy import create_engine

from app import db


def test_init_db_uses_create_all_for_sqlite(monkeypatch) -> None:
    test_engine = create_engine("sqlite:///:memory:")
    create_all = Mock()
    upgrade = Mock()
    monkeypatch.setattr(db, "engine", test_engine)
    monkeypatch.setattr(db.settings, "app_env", "local")
    monkeypatch.setattr(db.Base.metadata, "create_all", create_all)
    monkeypatch.setattr(db.alembic_command, "upgrade", upgrade)

    db.init_db()

    create_all.assert_called_once_with(bind=test_engine)
    upgrade.assert_not_called()


def test_init_db_uses_alembic_for_postgresql(monkeypatch) -> None:
    test_engine = create_engine("postgresql+psycopg://ontology:ontology@localhost:5432/ontology")
    create_all = Mock()
    upgrade = Mock()
    monkeypatch.setattr(db, "engine", test_engine)
    monkeypatch.setattr(db.settings, "app_env", "local")
    monkeypatch.setattr(db.Base.metadata, "create_all", create_all)
    monkeypatch.setattr(db.alembic_command, "upgrade", upgrade)

    db.init_db()

    create_all.assert_not_called()
    upgrade.assert_called_once()
    cfg, revision = upgrade.call_args.args
    assert revision == "head"
    assert cfg.get_main_option("sqlalchemy.url") == "postgresql+psycopg://ontology:ontology@localhost:5432/ontology"


def test_alembic_config_accepts_percent_encoded_database_url() -> None:
    database_url = (
        "postgresql+psycopg://ontology:ontology@localhost:5432/ontology"
        "?options=-csearch_path%3Dontology_check%2Cpublic"
    )

    cfg = db._alembic_config(database_url)

    assert cfg.get_main_option("sqlalchemy.url") == database_url


def test_init_db_rejects_sqlite_in_production(monkeypatch) -> None:
    monkeypatch.setattr(db, "engine", create_engine("sqlite:///:memory:"))
    monkeypatch.setattr(db.settings, "app_env", "production")

    with pytest.raises(RuntimeError, match="SQLite is not allowed"):
        db.init_db()
