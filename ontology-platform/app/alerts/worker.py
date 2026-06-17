from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import objectset
from app.models import AlertEventModel, ObjectSetSubscriptionModel
from app.schemas import Actor, ObjectSetOp


@dataclass(frozen=True)
class AlertRunResult:
    processed: int
    enqueued: int


def run_alert_subscriptions_once(db: Session) -> AlertRunResult:
    db.flush()
    subscriptions = (
        db.execute(select(ObjectSetSubscriptionModel).order_by(ObjectSetSubscriptionModel.key)).scalars().all()
    )
    enqueued = 0
    now = dt.datetime.now(dt.UTC)
    for subscription in subscriptions:
        actor = Actor.model_validate(subscription.actor)
        pipeline = [ObjectSetOp.model_validate(step) for step in subscription.pipeline]
        emitted_rids: set[str] = set()
        limit = 1000
        while True:
            result = objectset.evaluate(db, subscription.base_type, pipeline, actor, limit=limit)
            for obj in result.objects:
                if obj.rid in emitted_rids or _alert_exists(db, subscription.key, obj.rid):
                    continue
                db.add(
                    AlertEventModel(
                        subscription_key=subscription.key,
                        object_rid=obj.rid,
                        object_type=obj.type,
                        payload={
                            "subscription_key": subscription.key,
                            "object_rid": obj.rid,
                            "object_type": obj.type,
                        },
                    )
                )
                emitted_rids.add(obj.rid)
                enqueued += 1
            if result.total < limit:
                break
            limit += 1000
        subscription.last_evaluated_at = now
        db.flush()
    return AlertRunResult(processed=len(subscriptions), enqueued=enqueued)


def _alert_exists(db: Session, subscription_key: str, object_rid: str) -> bool:
    return (
        db.execute(
            select(AlertEventModel.id)
            .where(AlertEventModel.subscription_key == subscription_key, AlertEventModel.object_rid == object_rid)
            .limit(1)
        ).first()
        is not None
    )
