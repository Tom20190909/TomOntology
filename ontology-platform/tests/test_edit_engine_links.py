from __future__ import annotations

import pytest
from sqlalchemy import func, select

from app.core import edit_engine
from app.core import edits as E
from app.db import SessionLocal, init_db
from app.models import EditLogModel, LinkModel, ObjectModel, OutboxModel, TenantModel
from app.seed.access_risk import seed

init_db()
with SessionLocal() as _db:
    seed(_db)


def _count(db, model: type) -> int:
    return int(db.scalar(select(func.count()).select_from(model)) or 0)


def test_link_edit_rejects_missing_endpoint_before_audit_or_outbox() -> None:
    with SessionLocal() as db:
        before_links = _count(db, LinkModel)
        before_edits = _count(db, EditLogModel)
        before_outbox = _count(db, OutboxModel)

        with pytest.raises(ValueError, match="link endpoint object not found"):
            edit_engine.apply(
                db,
                [E.link("ri.person.zhangwei", "accessedAsset", "ri.asset.missing")],
                actor="bob",
                action_key="test.invalid_link",
                idempotency_key="invalid-link-missing-endpoint",
            )
        db.rollback()

        assert _count(db, LinkModel) == before_links
        assert _count(db, EditLogModel) == before_edits
        assert _count(db, OutboxModel) == before_outbox


def test_link_edit_rejects_endpoint_type_mismatch_before_audit_or_outbox() -> None:
    with SessionLocal() as db:
        before_links = _count(db, LinkModel)
        before_edits = _count(db, EditLogModel)
        before_outbox = _count(db, OutboxModel)

        with pytest.raises(ValueError, match="link endpoint types do not match"):
            edit_engine.apply(
                db,
                [E.link("ri.person.zhangwei", "accessedAsset", "ri.person.lina")],
                actor="bob",
                action_key="test.invalid_link",
                idempotency_key="invalid-link-type-mismatch",
            )
        db.rollback()

        assert _count(db, LinkModel) == before_links
        assert _count(db, EditLogModel) == before_edits
        assert _count(db, OutboxModel) == before_outbox


def test_link_edit_rejects_cross_tenant_endpoints_before_audit_or_outbox() -> None:
    with SessionLocal() as db:
        if db.get(TenantModel, "link-gap") is None:
            db.add(TenantModel(key="link-gap", display_name="Link Gap"))
        if db.get(ObjectModel, "ri.asset.link_gap") is None:
            db.add(
                ObjectModel(
                    rid="ri.asset.link_gap",
                    tenant_key="link-gap",
                    type="Asset",
                    primary_key={"asset_id": "link-gap"},
                    properties={"name": "Link Gap"},
                    security={"classification": "internal"},
                )
            )
            db.commit()
        before_links = _count(db, LinkModel)
        before_edits = _count(db, EditLogModel)
        before_outbox = _count(db, OutboxModel)

        with pytest.raises(ValueError, match="link endpoints cross tenant boundary"):
            edit_engine.apply(
                db,
                [E.link("ri.person.zhangwei", "accessedAsset", "ri.asset.link_gap")],
                actor="bob",
                action_key="test.invalid_link",
                idempotency_key="invalid-link-cross-tenant",
            )
        db.rollback()

        assert _count(db, LinkModel) == before_links
        assert _count(db, EditLogModel) == before_edits
        assert _count(db, OutboxModel) == before_outbox
