from __future__ import annotations

from sqlalchemy import select

from app.api.deps import USERS
from app.core import edit_engine
from app.core import edits as E
from app.db import SessionLocal, init_db
from app.models import GraphLinkProjectionModel, ObjectSearchProjectionModel, OutboxModel, ProjectionCheckpointModel
from app.projections.aggregate import aggregate_property_counts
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


def test_projection_worker_projects_link_and_unlink_edits_to_graph_projection() -> None:
    created = client.post(
        "/actions/access.request_review/invoke",
        json={"input": {"person_rid": "ri.person.zhangwei", "reason": "graph projection test"}},
        headers=BOB,
    )
    assert created.json()["status"] == "applied"
    finding_rid = created.json()["edits"][0]["rid"]

    with SessionLocal() as db:
        create_outbox = db.execute(select(OutboxModel).order_by(OutboxModel.id.desc()).limit(1)).scalars().one()
        result = run_projection_once(db)
        edge = (
            db.execute(
                select(GraphLinkProjectionModel).where(
                    GraphLinkProjectionModel.from_rid == finding_rid,
                    GraphLinkProjectionModel.link_type == "aboutPerson",
                    GraphLinkProjectionModel.to_rid == "ri.person.zhangwei",
                )
            )
            .scalars()
            .one()
        )
        graph_checkpoint = db.get(ProjectionCheckpointModel, "graph_links")
        db.commit()

    assert result.processed >= 1
    assert edge.deleted is False
    assert edge.projected_outbox_id == create_outbox.id
    assert graph_checkpoint is not None
    assert graph_checkpoint.last_outbox_id >= create_outbox.id

    revoked = client.post(
        "/actions/asset.revoke_access/invoke",
        json={
            "input": {
                "person_rid": "ri.person.lina",
                "asset_rid": "ri.asset.wiki",
                "reason": "graph projection unlink test",
            }
        },
        headers=BOB,
    )
    assert revoked.json()["status"] == "applied"

    with SessionLocal() as db:
        unlink_outbox = db.execute(select(OutboxModel).order_by(OutboxModel.id.desc()).limit(1)).scalars().one()
        result = run_projection_once(db)
        removed_edge = (
            db.execute(
                select(GraphLinkProjectionModel).where(
                    GraphLinkProjectionModel.from_rid == "ri.person.lina",
                    GraphLinkProjectionModel.link_type == "accessedAsset",
                    GraphLinkProjectionModel.to_rid == "ri.asset.wiki",
                )
            )
            .scalars()
            .one()
        )
        db.commit()

    assert result.processed >= 1
    assert removed_edge.deleted is True
    assert removed_edge.projected_outbox_id == unlink_outbox.id


def test_object_projection_carries_property_high_water_for_safe_aggregates() -> None:
    with SessionLocal() as db:
        applied = edit_engine.apply(
            db,
            [E.modify("ri.person.lina", "status", "active")],
            actor="bob",
            action_key="test.projection_highwater",
            idempotency_key=None,
        )
        assert applied
        db.flush()
        outbox = db.execute(select(OutboxModel).order_by(OutboxModel.id.desc()).limit(1)).scalars().one()
        result = run_projection_once(db)
        projection = db.get(ObjectSearchProjectionModel, "ri.person.lina")
        alice_salary = aggregate_property_counts(db, "Person", "salaryBand", USERS["alice"])
        bob_salary = aggregate_property_counts(db, "Person", "salaryBand", USERS["bob"])
        alice_status = aggregate_property_counts(db, "Person", "status", USERS["alice"])
        db.commit()

    assert result.processed >= 1
    assert projection is not None
    assert projection.projected_outbox_id == outbox.id
    assert projection.property_classifications["status"] == "internal"
    assert projection.property_classifications["salaryBand"] == "confidential"
    assert projection.property_classifications["riskScore"] == "confidential"
    assert projection.security_tokens == ["classification:internal"]
    assert projection.security_token_count == 1
    assert alice_salary.redacted is True
    assert alice_salary.buckets == {}
    assert bob_salary.redacted is False
    assert bob_salary.buckets["B5"] == 1
    assert alice_status.redacted is False
    assert alice_status.buckets["active"] >= 1


def test_object_projection_carries_security_tokens_for_search_index_filtering() -> None:
    with SessionLocal() as db:
        applied = edit_engine.apply(
            db,
            [E.modify("ri.asset.vault", "owner", "security")],
            actor="bob",
            action_key="test.projection_search_tokens",
            idempotency_key=None,
        )
        assert applied
        db.flush()
        outbox = db.execute(select(OutboxModel).order_by(OutboxModel.id.desc()).limit(1)).scalars().one()
        result = run_projection_once(db)
        projection = db.get(ObjectSearchProjectionModel, "ri.asset.vault")
        db.commit()

    assert result.processed >= 1
    assert projection is not None
    assert projection.projected_outbox_id == outbox.id
    assert projection.security_tokens == ["classification:secret", "compartment:project-x"]
    assert projection.security_token_count == 2
