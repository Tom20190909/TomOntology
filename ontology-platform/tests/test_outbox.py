from __future__ import annotations

from sqlalchemy import select

from app.db import SessionLocal
from app.models import OutboxModel
from tests.test_smoke import BOB, client


def test_action_apply_writes_outbox_event() -> None:
    body = {"input": {"finding_rid": "ri.riskfinding.rf1"}}

    response = client.post("/actions/risk.mark_false_positive/invoke", json=body, headers=BOB).json()

    assert response["status"] == "applied"
    with SessionLocal() as db:
        event = db.execute(select(OutboxModel).order_by(OutboxModel.id.desc()).limit(1)).scalar_one()

    assert event.topic == "ontology.edits.applied"
    assert event.published is False
    assert event.payload["actor"] == "bob"
    assert event.payload["action_key"] == "risk.mark_false_positive"
    assert event.payload["edits"] == response["edits"]


def test_idempotent_action_does_not_write_duplicate_outbox_event() -> None:
    body = {
        "input": {
            "person_rid": "ri.person.zhangwei",
            "reason": "outbox idempotency",
        }
    }

    with SessionLocal() as db:
        before = len(db.execute(select(OutboxModel)).scalars().all())

    first = client.post("/actions/access.request_review/invoke", json=body, headers=BOB).json()
    with SessionLocal() as db:
        after_first = len(db.execute(select(OutboxModel)).scalars().all())
    second = client.post("/actions/access.request_review/invoke", json=body, headers=BOB).json()
    with SessionLocal() as db:
        after_second = len(db.execute(select(OutboxModel)).scalars().all())

    assert first["status"] == "applied"
    assert second["status"] == "applied"
    assert second["edits"] == []
    assert after_first == before + 1
    assert after_second == after_first
