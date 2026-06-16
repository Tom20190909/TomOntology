from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core import edit_engine
from app.core import edits as E
from app.db import SessionLocal, init_db
from app.main import app
from app.models import AuditLogModel, EditLogModel, ObjectModel, OutboxModel, RawQualityDecisionModel, RawRowModel
from app.seed.access_risk import seed

init_db()
with SessionLocal() as _db:
    seed(_db)

client = TestClient(app)
ALICE = {"X-Actor-Id": "alice"}
BOB = {"X-Actor-Id": "bob"}


def _land_quality_batch() -> str:
    source_key = "hr.quality.people"
    batch_key = "hr.quality.people.1"
    created = client.post(
        "/sources",
        json={
            "key": source_key,
            "kind": "csv",
            "display_name": "HR Quality People",
            "config": {"path": "people.csv"},
        },
        headers=BOB,
    )
    assert created.status_code in {201, 409}
    landed = client.post(
        f"/sources/{source_key}/raw-batches",
        json={
            "batch_key": batch_key,
            "rows": [
                {"employee_id": "E-1", "email": "one@example.test"},
                {"employee_id": "E-2", "email": "not-an-email"},
                {"employee_id": "", "email": "missing-id@example.test"},
            ],
        },
        headers=BOB,
    )
    assert landed.status_code in {201, 409}
    return batch_key


def test_quality_rules_append_decisions_without_mutating_raw_or_objects() -> None:
    batch_key = _land_quality_batch()
    with SessionLocal() as db:
        object_count_before = len(db.execute(select(ObjectModel.rid)).all())

    response = client.post(
        "/actions/mapping.evaluate_quality/invoke",
        json={
            "input": {
                "batch_key": batch_key,
                "rule_version": "quality.v1",
                "rules": [
                    {"field": "email", "rule": "matches", "pattern": "^.+@.+$", "on_fail": "quarantine"},
                    {"field": "employee_id", "rule": "not_null", "on_fail": "reject"},
                ],
            }
        },
        headers=BOB,
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "applied"
    assert body["edits"][0]["op"] == "record_quality_decisions"
    assert body["edits"][0]["decision_count"] == 3

    with SessionLocal() as db:
        decisions = (
            db.execute(
                select(RawQualityDecisionModel)
                .where(RawQualityDecisionModel.batch_key == batch_key)
                .order_by(RawQualityDecisionModel.row_ordinal)
            )
            .scalars()
            .all()
        )
        raw_rows = (
            db.execute(select(RawRowModel).where(RawRowModel.batch_key == batch_key).order_by(RawRowModel.ordinal))
            .scalars()
            .all()
        )
        object_count_after = len(db.execute(select(ObjectModel.rid)).all())
        edit = (
            db.execute(
                select(EditLogModel)
                .where(EditLogModel.action_key == "mapping.evaluate_quality")
                .order_by(EditLogModel.id.desc())
                .limit(1)
            )
            .scalars()
            .one()
        )
        audit = (
            db.execute(
                select(AuditLogModel)
                .where(AuditLogModel.action_key == "mapping.evaluate_quality")
                .order_by(AuditLogModel.id.desc())
                .limit(1)
            )
            .scalars()
            .one()
        )
        outbox = db.execute(select(OutboxModel).order_by(OutboxModel.id.desc()).limit(1)).scalars().one()

    assert [decision.status for decision in decisions] == ["clean", "quarantined", "rejected"]
    assert decisions[1].failed_rules[0]["on_fail"] == "quarantine"
    assert decisions[2].failed_rules[0]["on_fail"] == "reject"
    assert [row.status for row in raw_rows] == ["landed", "landed", "landed"]
    assert object_count_after == object_count_before
    assert edit.payload["decision_count"] == 3
    assert "quality_decisions" not in edit.payload
    assert audit.edits[0]["decision_count"] == 3
    assert "quality_decisions" not in audit.edits[0]
    assert outbox.payload["edits"][0]["decision_count"] == 3
    assert "quality_decisions" not in outbox.payload["edits"][0]


def test_quality_rules_are_admin_only_and_idempotent() -> None:
    batch_key = _land_quality_batch()
    payload = {
        "input": {
            "batch_key": batch_key,
            "rule_version": "quality.idempotent",
            "rules": [{"field": "employee_id", "rule": "not_null", "on_fail": "reject"}],
        }
    }

    denied = client.post("/actions/mapping.evaluate_quality/invoke", json=payload, headers=ALICE)
    first = client.post("/actions/mapping.evaluate_quality/invoke", json=payload, headers=BOB)
    second = client.post("/actions/mapping.evaluate_quality/invoke", json=payload, headers=BOB)

    assert denied.json()["status"] == "denied"
    assert first.json()["status"] == "applied"
    assert second.json()["status"] == "applied"
    assert second.json()["edits"] == []
    with SessionLocal() as db:
        count = len(
            db.execute(
                select(RawQualityDecisionModel).where(
                    RawQualityDecisionModel.batch_key == batch_key,
                    RawQualityDecisionModel.rule_version == "quality.idempotent",
                )
            )
            .scalars()
            .all()
        )
    assert count == 3


def test_quality_rules_semantic_repeat_noops_but_conflicts_are_denied() -> None:
    batch_key = _land_quality_batch()
    payload = {
        "input": {
            "batch_key": batch_key,
            "rule_version": "quality.semantic-idempotent",
            "rules": [{"field": "employee_id", "rule": "not_null", "on_fail": "reject"}],
        }
    }
    semantic_repeat = {
        "input": {
            **payload["input"],
            "client_retry_id": "retry-with-different-action-hash",
        }
    }
    conflicting = {
        "input": {
            "batch_key": batch_key,
            "rule_version": "quality.semantic-idempotent",
            "rules": [{"field": "email", "rule": "matches", "pattern": "^.+@.+$", "on_fail": "quarantine"}],
        }
    }

    first = client.post("/actions/mapping.evaluate_quality/invoke", json=payload, headers=BOB)
    repeated = client.post("/actions/mapping.evaluate_quality/invoke", json=semantic_repeat, headers=BOB)
    conflict = client.post("/actions/mapping.evaluate_quality/invoke", json=conflicting, headers=BOB)

    assert first.json()["status"] == "applied"
    assert repeated.json()["status"] == "applied"
    assert repeated.json()["edits"] == []
    assert conflict.json()["status"] == "denied"
    with SessionLocal() as db:
        count = len(
            db.execute(
                select(RawQualityDecisionModel).where(
                    RawQualityDecisionModel.batch_key == batch_key,
                    RawQualityDecisionModel.rule_version == "quality.semantic-idempotent",
                )
            )
            .scalars()
            .all()
        )
    assert count == 3


def test_quality_decision_edit_rejects_row_identity_mismatch() -> None:
    batch_key = _land_quality_batch()
    with SessionLocal() as db:
        row = (
            db.execute(select(RawRowModel).where(RawRowModel.batch_key == batch_key).order_by(RawRowModel.ordinal))
            .scalars()
            .first()
        )
        assert row is not None
        edit = E.record_quality_decisions(
            source_key=row.source_key,
            batch_key=batch_key,
            rule_version="quality.bad-row-identity",
            decisions=[
                {
                    "row_id": row.id,
                    "row_ordinal": row.ordinal + 1,
                    "status": "clean",
                    "failed_rules": [],
                }
            ],
        )

        with pytest.raises(ValueError, match="row identity"):
            edit_engine.apply(
                db,
                [edit],
                actor="bob",
                action_key="mapping.evaluate_quality",
                idempotency_key="quality-bad-row-identity",
            )
        db.rollback()
        count = len(
            db.execute(
                select(RawQualityDecisionModel).where(
                    RawQualityDecisionModel.batch_key == batch_key,
                    RawQualityDecisionModel.rule_version == "quality.bad-row-identity",
                )
            )
            .scalars()
            .all()
        )

    assert count == 0
