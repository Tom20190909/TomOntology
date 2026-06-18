from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import action_runtime
from app.models import ActionTypeModel, ObjectModel, OutboxModel, ProjectionCheckpointModel
from app.projections.worker import run_projection_once
from app.schemas import ActionInvoke, Actor

CHECKPOINT = "rule_access_risk"
RULE_ACTION = "rule.evaluate_access_risk"
RULE_VERSION = "access-risk.high-access.v1"
RULE_ACTOR = Actor(id="rule-engine", roles=["admin"], clearance="secret", compartments=["project-x"])


@dataclass(frozen=True)
class RuleRunResult:
    processed: int
    materialized: int
    last_outbox_id: int


def run_access_risk_rules_once(db: Session, batch_size: int = 100) -> RuleRunResult:
    db.flush()
    run_projection_once(db, batch_size=batch_size)
    checkpoint = _checkpoint(db)
    events = (
        db.execute(
            select(OutboxModel)
            .where(OutboxModel.id > checkpoint.last_outbox_id)
            .order_by(OutboxModel.id)
            .limit(batch_size)
        )
        .scalars()
        .all()
    )
    action = db.get(ActionTypeModel, RULE_ACTION)
    processed = 0
    materialized = 0
    last_outbox_id = checkpoint.last_outbox_id
    for event in events:
        last_outbox_id = event.id
        event_processed = 0
        if event.topic == "ontology.edits.applied" and action is not None:
            for person_rid in sorted(_affected_person_rids(db, event.payload)):
                event_processed += 1
                result = action_runtime.invoke(
                    db,
                    action,
                    RULE_ACTOR,
                    ActionInvoke(
                        input={"person_rid": person_rid, "rule_version": RULE_VERSION},
                        dry_run=False,
                        approve=False,
                    ),
                )
                if result.status == "applied" and result.edits:
                    materialized += 1
        processed += event_processed
        checkpoint = _checkpoint(db)
        checkpoint.last_outbox_id = max(checkpoint.last_outbox_id, event.id)
        checkpoint.processed_count += event_processed
        checkpoint.updated_at = dt.datetime.now(dt.UTC)
        db.flush()
    return RuleRunResult(processed=processed, materialized=materialized, last_outbox_id=last_outbox_id)


def _checkpoint(db: Session) -> ProjectionCheckpointModel:
    checkpoint = db.get(ProjectionCheckpointModel, CHECKPOINT)
    if checkpoint is None:
        checkpoint = ProjectionCheckpointModel(name=CHECKPOINT)
        db.add(checkpoint)
        db.flush()
    return checkpoint


def _affected_person_rids(db: Session, payload: dict[str, Any]) -> set[str]:
    edits = payload.get("edits", [])
    if not isinstance(edits, list):
        return set()
    affected: set[str] = set()
    for edit in edits:
        if not isinstance(edit, dict):
            continue
        if edit.get("link_type") == "accessedAsset" and edit.get("op") in {"link", "unlink"}:
            from_rid = edit.get("from_rid")
            if isinstance(from_rid, str):
                affected.add(from_rid)
        rid = edit.get("rid") or edit.get("target_rid")
        if isinstance(rid, str):
            obj = db.get(ObjectModel, rid)
            if obj is not None and obj.type == "Person":
                affected.add(rid)
    return affected
