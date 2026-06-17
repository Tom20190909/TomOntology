from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.rag import project_object_context
from app.core import policy
from app.models import (
    GraphLinkProjectionModel,
    ObjectModel,
    ObjectSearchProjectionModel,
    OutboxModel,
    ProjectionCheckpointModel,
    PropertyTypeModel,
)

OBJECT_CHECKPOINT = "object_search"
GRAPH_CHECKPOINT = "graph_links"
VECTOR_CHECKPOINT = "ontology_vector"


@dataclass(frozen=True)
class ProjectionRunResult:
    processed: int
    last_outbox_id: int
    lag_seconds: float


def run_projection_once(db: Session, batch_size: int = 100) -> ProjectionRunResult:
    db.flush()
    object_checkpoint = _checkpoint(db, OBJECT_CHECKPOINT)
    graph_checkpoint = _checkpoint(db, GRAPH_CHECKPOINT)
    vector_checkpoint = _checkpoint(db, VECTOR_CHECKPOINT)
    object_events = _events_after(db, object_checkpoint.last_outbox_id, batch_size)
    graph_events = _events_after(db, graph_checkpoint.last_outbox_id, batch_size)
    vector_events = _events_after(db, vector_checkpoint.last_outbox_id, batch_size)
    now = dt.datetime.now(dt.UTC)

    object_processed, object_last_id, object_lag = _project_object_events(db, object_events, now)
    graph_processed, graph_last_id, graph_lag = _project_graph_events(db, graph_events, now)
    vector_processed, vector_last_id, vector_lag = _project_vector_events(db, vector_events, now)

    _update_checkpoint(object_checkpoint, object_processed, object_last_id, object_lag, now)
    _update_checkpoint(graph_checkpoint, graph_processed, graph_last_id, graph_lag, now)
    _update_checkpoint(vector_checkpoint, vector_processed, vector_last_id, vector_lag, now)

    processed = object_processed + graph_processed + vector_processed
    last_outbox_id = max(
        object_checkpoint.last_outbox_id,
        graph_checkpoint.last_outbox_id,
        vector_checkpoint.last_outbox_id,
    )
    lag_seconds = max(object_checkpoint.lag_seconds, graph_checkpoint.lag_seconds, vector_checkpoint.lag_seconds)
    return ProjectionRunResult(processed=processed, last_outbox_id=last_outbox_id, lag_seconds=lag_seconds)


def _events_after(db: Session, last_outbox_id: int, batch_size: int) -> list[OutboxModel]:
    return list(
        db.execute(
            select(OutboxModel).where(OutboxModel.id > last_outbox_id).order_by(OutboxModel.id).limit(batch_size)
        )
        .scalars()
        .all()
    )


def _project_object_events(db: Session, events: list[OutboxModel], now: dt.datetime) -> tuple[int, int, float]:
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
    return processed, last_outbox_id, lag_seconds


def _project_graph_events(db: Session, events: list[OutboxModel], now: dt.datetime) -> tuple[int, int, float]:
    processed = 0
    last_outbox_id = 0
    lag_seconds = 0.0
    for event in events:
        if event.topic != "ontology.edits.applied":
            last_outbox_id = event.id
            continue
        for edge in _link_edges(event.payload):
            _project_link(db, edge, event.id)
        db.flush()
        processed += 1
        last_outbox_id = event.id
        event_ts = event.ts
        if event_ts.tzinfo is None:
            event_ts = event_ts.replace(tzinfo=dt.UTC)
        lag_seconds = max(lag_seconds, (now - event_ts).total_seconds())
    return processed, last_outbox_id, lag_seconds


def _project_vector_events(db: Session, events: list[OutboxModel], now: dt.datetime) -> tuple[int, int, float]:
    processed = 0
    last_outbox_id = 0
    lag_seconds = 0.0
    for event in events:
        if event.topic != "ontology.edits.applied":
            last_outbox_id = event.id
            continue
        for rid in _object_rids(event.payload):
            project_object_context(db, rid, event.id)
        db.flush()
        processed += 1
        last_outbox_id = event.id
        event_ts = event.ts
        if event_ts.tzinfo is None:
            event_ts = event_ts.replace(tzinfo=dt.UTC)
        lag_seconds = max(lag_seconds, (now - event_ts).total_seconds())
    return processed, last_outbox_id, lag_seconds


def _update_checkpoint(
    checkpoint: ProjectionCheckpointModel,
    processed: int,
    last_outbox_id: int,
    lag_seconds: float,
    now: dt.datetime,
) -> None:
    checkpoint.last_outbox_id = max(checkpoint.last_outbox_id, last_outbox_id)
    checkpoint.processed_count += processed
    checkpoint.lag_seconds = max(0.0, lag_seconds)
    checkpoint.updated_at = now


def _checkpoint(db: Session, name: str) -> ProjectionCheckpointModel:
    checkpoint = db.get(ProjectionCheckpointModel, name)
    if checkpoint is None:
        checkpoint = ProjectionCheckpointModel(name=name)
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


def _link_edges(payload: dict[str, Any]) -> list[dict[str, str | bool]]:
    edges: list[dict[str, str | bool]] = []
    edits = payload.get("edits", [])
    if not isinstance(edits, list):
        return edges
    for edit in edits:
        if not isinstance(edit, dict):
            continue
        if edit.get("op") not in {"link", "unlink"}:
            continue
        from_rid = edit.get("from_rid")
        link_type = edit.get("link_type")
        to_rid = edit.get("to_rid")
        if not all(isinstance(value, str) and value for value in (from_rid, link_type, to_rid)):
            raise ValueError("link projection event is missing edge identity")
        edges.append(
            {
                "from_rid": str(from_rid),
                "link_type": str(link_type),
                "to_rid": str(to_rid),
                "deleted": edit["op"] == "unlink",
            }
        )
    return edges


def _project_object(db: Session, rid: str, outbox_id: int) -> None:
    obj = db.get(ObjectModel, rid)
    if obj is None:
        raise ValueError(f"projection object not found: {rid}")
    property_classifications = _property_classifications(db, obj)
    security_token_fields = policy.opensearch_document_security_tokens(obj.security or {})
    projection = db.get(ObjectSearchProjectionModel, rid)
    if projection is None:
        db.add(
            ObjectSearchProjectionModel(
                rid=obj.rid,
                tenant_key=obj.tenant_key,
                type=obj.type,
                primary_key=obj.primary_key,
                properties=obj.properties,
                property_classifications=property_classifications,
                security_tokens=security_token_fields["security_tokens"],
                security_token_count=security_token_fields["security_token_count"],
                security=obj.security,
                deleted=obj.deleted,
                projected_outbox_id=outbox_id,
                projected_at=dt.datetime.now(dt.UTC),
            )
        )
        return
    projection.tenant_key = obj.tenant_key
    projection.type = obj.type
    projection.primary_key = obj.primary_key
    projection.properties = obj.properties
    projection.property_classifications = property_classifications
    projection.security_tokens = security_token_fields["security_tokens"]
    projection.security_token_count = security_token_fields["security_token_count"]
    projection.security = obj.security
    projection.deleted = obj.deleted
    projection.projected_outbox_id = outbox_id
    projection.projected_at = dt.datetime.now(dt.UTC)


def _property_classifications(db: Session, obj: ObjectModel) -> dict[str, str]:
    rows = db.execute(select(PropertyTypeModel).where(PropertyTypeModel.object_type_key == obj.type)).scalars().all()
    classifications = {row.key: row.classification for row in rows}

    from app.ontology.functions import DERIVED

    for key, fn in DERIVED.items():
        object_type, property_key = key.split(".", 1)
        if object_type == obj.type:
            _, classification = fn(db, obj)
            classifications[property_key] = classification
    return classifications


def _project_link(db: Session, edge: dict[str, str | bool], outbox_id: int) -> None:
    from_obj = db.get(ObjectModel, str(edge["from_rid"]))
    to_obj = db.get(ObjectModel, str(edge["to_rid"]))
    if from_obj is None or to_obj is None:
        raise ValueError("graph projection link endpoint object not found")
    if from_obj.tenant_key != to_obj.tenant_key:
        raise ValueError("graph projection link endpoints cross tenant boundary")
    existing = (
        db.execute(
            select(GraphLinkProjectionModel).where(
                GraphLinkProjectionModel.from_rid == edge["from_rid"],
                GraphLinkProjectionModel.link_type == edge["link_type"],
                GraphLinkProjectionModel.to_rid == edge["to_rid"],
            )
        )
        .scalars()
        .one_or_none()
    )
    if existing is None:
        db.add(
            GraphLinkProjectionModel(
                tenant_key=from_obj.tenant_key,
                from_rid=str(edge["from_rid"]),
                link_type=str(edge["link_type"]),
                to_rid=str(edge["to_rid"]),
                deleted=bool(edge["deleted"]),
                projected_outbox_id=outbox_id,
                projected_at=dt.datetime.now(dt.UTC),
            )
        )
        return
    existing.tenant_key = from_obj.tenant_key
    existing.deleted = bool(edge["deleted"])
    existing.projected_outbox_id = outbox_id
    existing.projected_at = dt.datetime.now(dt.UTC)
