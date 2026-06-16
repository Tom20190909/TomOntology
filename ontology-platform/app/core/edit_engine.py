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
from app.models import EditLogModel, LinkModel, ObjectModel, OutboxModel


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

            payload = e.model_dump(exclude_none=True)
            db.add(
                EditLogModel(
                    op=e.op,
                    target_rid=e.target_rid or e.rid or e.from_rid,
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
