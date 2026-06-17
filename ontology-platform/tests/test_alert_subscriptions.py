from __future__ import annotations

from sqlalchemy import select

from app.alerts.worker import run_alert_subscriptions_once
from app.api.deps import USERS
from app.db import SessionLocal
from app.models import AlertEventModel, ObjectSetSubscriptionModel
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
