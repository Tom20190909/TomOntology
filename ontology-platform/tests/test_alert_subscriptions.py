from __future__ import annotations

from sqlalchemy import select

from app.alerts.worker import run_alert_subscriptions_once
from app.api.deps import USERS
from app.core import edit_engine, objectset
from app.core import edits as E
from app.db import SessionLocal
from app.models import AlertEventModel, ObjectSetSubscriptionModel
from app.schemas import ObjectSetOp
from tests.test_conclusion_explanation import _materialize_finding


def test_objectset_subscription_enqueues_only_authorized_new_members() -> None:
    with SessionLocal() as db:
        db.add(
            ObjectSetSubscriptionModel(
                key="bob.high-risk-findings",
                display_name="Bob high-risk findings",
                owner="bob",
                base_type="RiskFinding",
                pipeline=[{"op": "filter", "args": {"property": "status", "operator": "eq", "value": "open"}}],
                actor=USERS["bob"].model_dump(),
            )
        )
        db.add(
            ObjectSetSubscriptionModel(
                key="alice.high-risk-findings",
                display_name="Alice high-risk findings",
                owner="alice",
                base_type="RiskFinding",
                pipeline=[{"op": "filter", "args": {"property": "status", "operator": "eq", "value": "open"}}],
                actor=USERS["alice"].model_dump(),
            )
        )
        baseline = run_alert_subscriptions_once(db)
        db.commit()

    finding_rid = _materialize_finding("access-risk.alert.subscription.v1")

    with SessionLocal() as db:
        first = run_alert_subscriptions_once(db)
        second = run_alert_subscriptions_once(db)
        alerts = db.execute(select(AlertEventModel).where(AlertEventModel.object_rid == finding_rid)).scalars().all()
        db.commit()

    assert baseline.processed == 2
    assert first.enqueued == 1
    assert second.enqueued == 0
    assert [(alert.subscription_key, alert.object_rid) for alert in alerts] == [("bob.high-risk-findings", finding_rid)]
    assert alerts[0].payload["object_type"] == "RiskFinding"
    assert alerts[0].payload["object_rid"] == finding_rid


def test_objectset_subscription_reaches_members_beyond_first_page() -> None:
    status = "pagination-open"
    subscription_key = "bob.pagination-findings"
    pipeline = [{"op": "filter", "args": {"property": "status", "operator": "eq", "value": status}}]
    with SessionLocal() as db:
        edits = [
            E.create(
                "RiskFinding",
                rid=f"ri.riskfinding.pagination.{index:04d}",
                primary_key={"pagination": index},
                properties={"severity": "medium", "status": status, "reason": "pagination test"},
                security={"classification": "internal"},
            )
            for index in range(1005)
        ]
        applied = edit_engine.apply(
            db,
            edits,
            actor="bob",
            action_key="test.alert.pagination",
            idempotency_key="test-alert-pagination",
        )
        assert len(applied) == 1005
        db.flush()

        first_page = objectset.evaluate(
            db,
            "RiskFinding",
            [ObjectSetOp.model_validate(step) for step in pipeline],
            USERS["bob"],
            limit=1000,
        )
        assert len(first_page.objects) == 1000
        db.add(
            ObjectSetSubscriptionModel(
                key=subscription_key,
                display_name="Bob pagination findings",
                owner="bob",
                base_type="RiskFinding",
                pipeline=pipeline,
                actor=USERS["bob"].model_dump(),
            )
        )
        for obj in first_page.objects:
            db.add(
                AlertEventModel(
                    subscription_key=subscription_key,
                    object_rid=obj.rid,
                    object_type=obj.type,
                    payload={"subscription_key": subscription_key, "object_rid": obj.rid, "object_type": obj.type},
                )
            )
        db.flush()

        result = run_alert_subscriptions_once(db)
        alert_count = (
            db.execute(select(AlertEventModel).where(AlertEventModel.subscription_key == subscription_key))
            .scalars()
            .all()
        )
        db.commit()

    assert result.enqueued == 5
    assert len(alert_count) == 1005
