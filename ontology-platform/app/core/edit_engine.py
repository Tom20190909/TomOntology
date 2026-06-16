"""Edit Engine (V3 ch.3.2/3.3).

Responsibilities:
  * simulate(edits) -> declarative diff, no side effects (powers dry-run/approval preview)
  * apply(edits) -> transactionally mutate the System of Record + append to edit_log
  * idempotency via idempotency_key
Compensation = applying the inverse Edits (helper provided).
"""

from __future__ import annotations

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.edits import Edit
from app.core.tracing import tracer
from app.models import (
    EditLogModel,
    LinkModel,
    ObjectModel,
    OutboxModel,
    RawBatchModel,
    RawRowModel,
    SourceRegistryModel,
)


def audit_payload(edit: Edit) -> dict:
    if edit.op == "land_raw_batch":
        payload = edit.model_dump(exclude_none=True, exclude={"rows"})
        payload["row_count"] = len(edit.rows)
        return payload
    return edit.model_dump(exclude_none=True)


def simulate(db: Session, edits: list[Edit]) -> dict:
    """Project edits onto current state and return a before/after diff."""
    changes: list[dict] = []
    for e in edits:
        if e.op == "create":
            changes.append({"op": "create", "type": e.type, "rid": e.rid, "after": e.properties})
        elif e.op == "modify":
            obj = db.get(ObjectModel, e.target_rid)
            before = obj.properties.get(e.property) if obj else None
            changes.append(
                {"op": "modify", "rid": e.target_rid, "property": e.property, "before": before, "after": e.value}
            )
        elif e.op in ("link", "unlink"):
            changes.append({"op": e.op, "from": e.from_rid, "link": e.link_type, "to": e.to_rid})
        elif e.op == "delete":
            changes.append({"op": "delete", "rid": e.target_rid})
        elif e.op == "register_source":
            changes.append({"op": "register_source", "key": e.source_key, "kind": e.source_kind})
        elif e.op == "land_raw_batch":
            changes.append({"op": "land_raw_batch", "key": e.batch_key, "source": e.source_key, "rows": len(e.rows)})
    return {"changes": changes, "count": len(changes)}


def _already_applied(db: Session, idempotency_key: str | None) -> bool:
    if not idempotency_key:
        return False
    stmt = (
        select(EditLogModel.id)
        .where(
            or_(
                EditLogModel.idempotency_key == idempotency_key,
                EditLogModel.idempotency_key.like(f"{idempotency_key}:%"),
            )
        )
        .limit(1)
    )
    return db.execute(stmt).first() is not None


def apply(
    db: Session,
    edits: list[Edit],
    *,
    actor: str,
    action_key: str | None = None,
    idempotency_key: str | None = None,
) -> list[dict]:
    """Apply edits in one transaction. Returns the list of applied edit payloads."""
    with tracer.start_as_current_span("edit.apply") as span:
        span.set_attribute("edit.count", len(edits))
        if action_key is not None:
            span.set_attribute("action.key", action_key)
        if _already_applied(db, idempotency_key):
            span.set_attribute("edit.idempotent_noop", True)
            return []  # idempotent no-op

        applied: list[dict] = []
        for index, e in enumerate(edits):
            if e.op == "create":
                db.add(
                    ObjectModel(
                        rid=e.rid,
                        type=e.type,
                        primary_key=e.primary_key,
                        properties=e.properties,
                        security=e.security or {"classification": "internal"},
                        provenance=e.provenance,
                    )
                )
            elif e.op == "modify":
                obj = db.get(ObjectModel, e.target_rid)
                if obj is None:
                    raise ValueError(f"modify target not found: {e.target_rid}")
                props = dict(obj.properties)
                props[e.property] = e.value
                obj.properties = props
                obj.version += 1
            elif e.op == "link":
                db.add(LinkModel(from_rid=e.from_rid, link_type=e.link_type, to_rid=e.to_rid))
            elif e.op == "unlink":
                db.query(LinkModel).filter_by(from_rid=e.from_rid, link_type=e.link_type, to_rid=e.to_rid).delete()
            elif e.op == "delete":
                obj = db.get(ObjectModel, e.target_rid)
                if obj:
                    obj.deleted = True
            elif e.op == "register_source":
                if e.source_key is None or e.source_kind is None or e.display_name is None:
                    raise ValueError("register_source edit is missing required source metadata")
                if db.get(SourceRegistryModel, e.source_key):
                    raise ValueError(f"source already exists: {e.source_key}")
                db.add(
                    SourceRegistryModel(
                        key=e.source_key,
                        kind=e.source_kind,
                        display_name=e.display_name,
                        config=e.config,
                        classification=e.classification or "internal",
                        created_by=actor,
                    )
                )
            elif e.op == "land_raw_batch":
                if e.source_key is None or e.batch_key is None:
                    raise ValueError("land_raw_batch edit is missing source or batch key")
                if db.get(SourceRegistryModel, e.source_key) is None:
                    raise ValueError(f"source not found: {e.source_key}")
                if db.get(RawBatchModel, e.batch_key):
                    raise ValueError(f"raw batch already exists: {e.batch_key}")
                db.add(
                    RawBatchModel(
                        key=e.batch_key,
                        source_key=e.source_key,
                        source_version=e.source_version or 1,
                        status=e.status or "landed",
                        row_count=len(e.rows),
                        provenance=e.provenance,
                        created_by=actor,
                    )
                )
                for ordinal, row in enumerate(e.rows):
                    db.add(
                        RawRowModel(
                            batch_key=e.batch_key,
                            source_key=e.source_key,
                            ordinal=ordinal,
                            data=row,
                            provenance={"batch_key": e.batch_key, "source_key": e.source_key, "ordinal": ordinal},
                            status=e.status or "landed",
                        )
                    )

            payload = audit_payload(e)
            db.add(
                EditLogModel(
                    op=e.op,
                    target_rid=e.target_rid or e.rid or e.from_rid or e.batch_key or e.source_key,
                    payload=payload,
                    action_key=action_key,
                    actor=actor,
                    idempotency_key=f"{idempotency_key}:{index}" if idempotency_key else None,
                )
            )
            applied.append(payload)
        if applied:
            db.add(
                OutboxModel(
                    topic="ontology.edits.applied",
                    payload={
                        "actor": actor,
                        "action_key": action_key,
                        "idempotency_key": idempotency_key,
                        "edits": applied,
                    },
                )
            )
        span.set_attribute("edit.applied_count", len(applied))
        return applied
