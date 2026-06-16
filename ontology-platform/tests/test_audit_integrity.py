from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from app import models  # noqa: F401
from app.core.audit import verify_audit_chain, write_audit
from app.db import Base
from app.models import AuditLogModel


@contextmanager
def audit_session() -> Iterator[Session]:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    session_factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)
    with session_factory() as db:
        yield db


def test_audit_log_writes_hash_chain() -> None:
    with audit_session() as db:
        first = write_audit(
            db,
            actor="bob",
            action_key="risk.mark_false_positive",
            purpose="security_investigation",
            decision={"allowed": True},
            edits=[],
            simulation={},
            status="applied",
        )
        second = write_audit(
            db,
            actor="bob",
            action_key="asset.revoke_access",
            purpose="security_investigation",
            decision={"allowed": True},
            edits=[],
            simulation={},
            status="pending_approval",
        )
        db.commit()

        assert first.prev_hash is None
        assert first.row_hash
        assert second.prev_hash == first.row_hash
        assert second.row_hash
        assert verify_audit_chain(db) is True


def test_audit_chain_detects_tampering() -> None:
    with audit_session() as db:
        row = write_audit(
            db,
            actor="bob",
            action_key="risk.mark_false_positive",
            purpose="security_investigation",
            decision={"allowed": True},
            edits=[],
            simulation={},
            status="applied",
        )
        db.commit()

        persisted = db.execute(select(AuditLogModel).where(AuditLogModel.id == row.id)).scalar_one()
        persisted.status = "denied"
        db.commit()

        assert verify_audit_chain(db) is False
