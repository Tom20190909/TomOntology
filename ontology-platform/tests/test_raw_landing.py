from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db import SessionLocal, init_db
from app.main import app
from app.models import (
    ActionTypeModel,
    AuditLogModel,
    EditLogModel,
    ObjectModel,
    OutboxModel,
    RawBatchModel,
    RawRowModel,
)
from app.seed.access_risk import seed

init_db()
with SessionLocal() as _db:
    seed(_db)

client = TestClient(app)
ALICE = {"X-Actor-Id": "alice"}
BOB = {"X-Actor-Id": "bob"}


def _register_source(key: str) -> None:
    response = client.post(
        "/sources",
        json={
            "key": key,
            "kind": "csv",
            "display_name": key,
            "config": {"path": f"s3://enterprise-access-risk/{key}.csv", "auth_ref": "vault://raw/reader"},
        },
        headers=BOB,
    )
    assert response.status_code in {201, 409}


def test_admin_can_land_raw_batch_without_materializing_objects() -> None:
    source_key = "hr.raw.people"
    batch_key = "hr.raw.people.2026-06-16T08-00-00Z"
    _register_source(source_key)
    with SessionLocal() as db:
        object_count_before = len(db.execute(select(ObjectModel.rid)).all())

    response = client.post(
        f"/sources/{source_key}/raw-batches",
        json={
            "batch_key": batch_key,
            "source_version": 1,
            "status": "landed",
            "provenance": {"connector": "manual-test", "pulled_at": "2026-06-16T08:00:00Z"},
            "rows": [
                {"employee_id": "E-1", "email": "one@example.test"},
                {"employee_id": "E-2", "email": "two@example.test"},
            ],
        },
        headers=BOB,
    )

    assert response.status_code == 201
    body = response.json()
    assert body["key"] == batch_key
    assert body["source_key"] == source_key
    assert body["row_count"] == 2
    assert body["status"] == "landed"

    with SessionLocal() as db:
        object_count_after = len(db.execute(select(ObjectModel.rid)).all())
        batch = db.get(RawBatchModel, batch_key)
        rows = db.execute(select(RawRowModel).where(RawRowModel.batch_key == batch_key)).scalars().all()
        edit = db.execute(
            select(EditLogModel).where(EditLogModel.target_rid == batch_key).order_by(EditLogModel.id.desc())
        ).scalar_one()
        outbox = db.execute(select(OutboxModel).order_by(OutboxModel.id.desc()).limit(1)).scalar_one()

    assert object_count_after == object_count_before
    assert batch is not None
    assert batch.row_count == 2
    assert [row.ordinal for row in rows] == [0, 1]
    assert rows[0].data == {"employee_id": "E-1", "email": "one@example.test"}
    assert edit.op == "land_raw_batch"
    assert edit.action_key == "source.land_raw_batch"
    assert edit.payload["row_count"] == 2
    assert "rows" not in edit.payload
    assert outbox.payload["action_key"] == "source.land_raw_batch"
    assert "rows" not in outbox.payload["edits"][0]


def test_raw_landing_requires_admin_and_registered_source() -> None:
    response = client.post(
        "/sources/missing.source/raw-batches",
        json={"batch_key": "missing.batch", "rows": [{"id": 1}]},
        headers=BOB,
    )
    assert response.status_code == 404

    source_key = "hr.raw.forbidden"
    _register_source(source_key)
    denied = client.post(
        f"/sources/{source_key}/raw-batches",
        json={"batch_key": "hr.raw.forbidden.1", "rows": [{"id": 1}]},
        headers=ALICE,
    )
    assert denied.status_code == 403

    missing_denied = client.post(
        "/sources/unknown.to.alice/raw-batches",
        json={"batch_key": "alice.cannot.probe.missing", "rows": [{"id": 1}]},
        headers=ALICE,
    )
    assert missing_denied.status_code == 403

    _register_source("hr.raw.duplicate")
    duplicate_key = "hr.raw.duplicate.1"
    created = client.post(
        "/sources/hr.raw.duplicate/raw-batches",
        json={"batch_key": duplicate_key, "rows": [{"id": 1}]},
        headers=BOB,
    )
    assert created.status_code == 201
    duplicate_denied = client.post(
        "/sources/hr.raw.duplicate/raw-batches",
        json={"batch_key": duplicate_key, "rows": [{"id": 2}]},
        headers=ALICE,
    )
    assert duplicate_denied.status_code == 403


def test_raw_landing_dry_run_does_not_expose_raw_rows_in_audit() -> None:
    source_key = "hr.raw.dryrun"
    _register_source(source_key)
    response = client.post(
        "/actions/source.land_raw_batch/invoke",
        json={
            "dry_run": True,
            "input": {
                "source_key": source_key,
                "batch_key": "hr.raw.dryrun.1",
                "rows": [{"employee_id": "E-secret", "token": "should-not-copy"}],
            },
        },
        headers=BOB,
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "simulated"
    assert body["edits"][0]["op"] == "land_raw_batch"
    assert body["edits"][0]["row_count"] == 1
    assert "rows" not in body["edits"][0]

    with SessionLocal() as db:
        audit = db.execute(
            select(AuditLogModel)
            .where(AuditLogModel.action_key == "source.land_raw_batch")
            .order_by(AuditLogModel.id.desc())
            .limit(1)
        ).scalar_one()

    assert audit.status == "simulated"
    assert audit.edits[0]["row_count"] == 1
    assert "rows" not in audit.edits[0]


def test_seed_backfills_new_action_types_when_domain_already_exists() -> None:
    with SessionLocal() as db:
        db.query(ActionTypeModel).filter(ActionTypeModel.key == "source.land_raw_batch").delete()
        db.commit()

    with SessionLocal() as db:
        seed(db)
        action = db.get(ActionTypeModel, "source.land_raw_batch")

    assert action is not None
