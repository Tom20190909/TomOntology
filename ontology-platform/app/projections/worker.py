from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import ObjectModel, ObjectSearchProjectionModel, OutboxModel, ProjectionCheckpointModel

CHECKPOINT_NAME = "object_search"


@dataclass(frozen=True)
class ProjectionRunResult:
    processed: int
    last_outbox_id: int
    lag_seconds: float


def run_projection_once(db: Session, batch_size: int = 100) -> ProjectionRunResult:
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
    if not events:
        checkpoint.lag_seconds = 0.0
        return ProjectionRunResult(
            processed=0,
            last_outbox_id=checkpoint.last_outbox_id,
            lag_seconds=0.0,
        )

    now = dt.datetime.now(dt.UTC)
    processed = 0
    last_outbox_id = 0
    lag_seconds = 0.0
    for event in events:
        if event.topic != "ontology.edits.applied":
            last_outbox_id = event.id
            continue
        for rid in _object_rids(event.payload):
            _project_object(db, rid, event.id)
        db.flush()
        processed += 1
        last_outbox_id = event.id
        event_ts = event.ts
        if event_ts.tzinfo is None:
            event_ts = event_ts.replace(tzinfo=dt.UTC)
        lag_seconds = max(lag_seconds, (now - event_ts).total_seconds())

    checkpoint.last_outbox_id = max(checkpoint.last_outbox_id, last_outbox_id)
    checkpoint.processed_count += processed
    checkpoint.lag_seconds = max(0.0, lag_seconds)
    checkpoint.updated_at = now
    return ProjectionRunResult(processed=processed, last_outbox_id=checkpoint.last_outbox_id, lag_seconds=lag_seconds)


def _checkpoint(db: Session) -> ProjectionCheckpointModel:
    checkpoint = db.get(ProjectionCheckpointModel, CHECKPOINT_NAME)
    if checkpoint is None:
        checkpoint = ProjectionCheckpointModel(name=CHECKPOINT_NAME)
        db.add(checkpoint)
        db.flush()
    return checkpoint


def _object_rids(payload: dict[str, Any]) -> set[str]:
    rids: set[str] = set()
    edits = payload.get("edits", [])
    if not isinstance(edits, list):
        return rids
    for edit in edits:
        if not isinstance(edit, dict):
            continue
        rid = edit.get("rid") or edit.get("target_rid")
        if isinstance(rid, str) and rid.startswith("ri."):
            rids.add(rid)
    return rids


def _project_object(db: Session, rid: str, outbox_id: int) -> None:
    obj = db.get(ObjectModel, rid)
    if obj is None:
        raise ValueError(f"projection object not found: {rid}")
    projection = db.get(ObjectSearchProjectionModel, rid)
    if projection is None:
        db.add(
            ObjectSearchProjectionModel(
                rid=obj.rid,
                type=obj.type,
                primary_key=obj.primary_key,
                properties=obj.properties,
                security=obj.security,
                deleted=obj.deleted,
                projected_outbox_id=outbox_id,
                projected_at=dt.datetime.now(dt.UTC),
            )
        )
        return
    projection.type = obj.type
    projection.primary_key = obj.primary_key
    projection.properties = obj.properties
    projection.security = obj.security
    projection.deleted = obj.deleted
    projection.projected_outbox_id = outbox_id
    projection.projected_at = dt.datetime.now(dt.UTC)
