from __future__ import annotations

from sqlalchemy import select

from app.db import SessionLocal, init_db
from app.models import ObjectSearchProjectionModel, OutboxModel, ProjectionCheckpointModel
from app.projections.worker import run_projection_once
from app.seed.access_risk import seed
from tests.test_smoke import BOB, client

init_db()
with SessionLocal() as _db:
    seed(_db)


def test_projection_worker_consumes_outbox_into_object_projection_with_lag() -> None:
    response = client.post(
        "/actions/access.request_review/invoke",
        json={"input": {"person_rid": "ri.person.zhangwei", "reason": "projection worker test"}},
        headers=BOB,
    )
    assert response.json()["status"] == "applied"
    created_rid = response.json()["edits"][0]["rid"]

    with SessionLocal() as db:
        outbox = db.execute(select(OutboxModel).order_by(OutboxModel.id.desc()).limit(1)).scalars().one()
        assert outbox.published is False

        result = run_projection_once(db)
        projection = db.get(ObjectSearchProjectionModel, created_rid)
        checkpoint = db.get(ProjectionCheckpointModel, "object_search")
        db.commit()

    assert result.processed >= 1
    assert projection is not None
    assert projection.rid == created_rid
    assert projection.type == "RiskFinding"
    assert projection.properties["reason"] == "projection worker test"
    assert projection.deleted is False
    assert projection.projected_outbox_id == outbox.id
    assert checkpoint is not None
    assert checkpoint.last_outbox_id >= outbox.id
    assert checkpoint.processed_count >= 1
    assert checkpoint.lag_seconds >= 0

    with SessionLocal() as db:
        assert db.get(OutboxModel, outbox.id).published is False
        second = run_projection_once(db)
        db.commit()

    assert second.processed == 0
