from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import current_actor
from app.core import action_runtime, objectset, policy
from app.core.objectset import _materialize, _property_classifications, _visible_links_of
from app.db import get_db
from app.models import ActionTypeModel, AuditLogModel, EditLogModel, ObjectModel, ObjectTypeModel
from app.schemas import ActionInvoke, ActionResult, Actor, ObjectOut, ObjectSetQuery, ObjectSetResult

router = APIRouter()
DbSession = Annotated[Session, Depends(get_db)]
CurrentActor = Annotated[Actor, Depends(current_actor)]


@router.get("/health")
def health() -> dict:
    return {"status": "ok"}


# ----------------------------------------------------------------- ontology
@router.get("/ontology/object-types")
def list_object_types(db: DbSession) -> list[dict]:
    rows = db.execute(select(ObjectTypeModel)).scalars().all()
    return [{"key": r.key, "displayName": r.display_name, **r.definition} for r in rows]


@router.get("/ontology/object-types/{key}")
def get_object_type(key: str, db: DbSession) -> dict:
    r = db.get(ObjectTypeModel, key)
    if not r:
        raise HTTPException(404, "object type not found")
    return {"key": r.key, "displayName": r.display_name, **r.definition}


@router.get("/ontology/action-types")
def list_action_types(db: DbSession) -> list[dict]:
    rows = db.execute(select(ActionTypeModel)).scalars().all()
    return [{"key": r.key, "displayName": r.display_name, "targetType": r.target_type, **r.definition} for r in rows]


# ----------------------------------------------------------------- ObjectSet
@router.post("/objectsets/query", response_model=ObjectSetResult)
def query_objectset(q: ObjectSetQuery, db: DbSession, actor: CurrentActor) -> ObjectSetResult:
    return objectset.evaluate(db, q.base_type, q.pipeline, actor, q.limit)


# ----------------------------------------------------------------- single object
@router.get("/objects/{rid}", response_model=ObjectOut)
def get_object(rid: str, db: DbSession, actor: CurrentActor) -> ObjectOut:
    policy.install_database_policy_context(db, actor)
    obj = db.get(ObjectModel, rid)
    if not obj or obj.deleted:
        raise HTTPException(404, "object not found")
    mat = _materialize(db, obj)
    sec = mat["security"]
    eff = {
        "classification": sec.get("effective_classification", sec.get("classification", "internal")),
        "compartments": sec.get("compartments", []),
    }
    if not policy.can_see_object(actor, obj.type, eff):
        raise HTTPException(403, "not authorized for this object")
    prop_classes = _property_classifications(db, obj.type)
    prop_classes.update(mat["security"].get("derived_classifications", {}))
    props, _ = policy.redact_properties(actor, mat["properties"], prop_classes)
    return ObjectOut(
        rid=obj.rid,
        type=obj.type,
        primary_key=obj.primary_key,
        properties=props,
        links=_visible_links_of(db, obj.rid, actor),
        security=mat["security"],
        provenance=obj.provenance,
    )


# ----------------------------------------------------------------- actions
@router.post("/actions/{key}/invoke", response_model=ActionResult)
def invoke_action(key: str, req: ActionInvoke, db: DbSession, actor: CurrentActor) -> ActionResult:
    action = db.get(ActionTypeModel, key)
    if not action:
        raise HTTPException(404, "action type not found")
    return action_runtime.invoke(db, action, actor, req)


# ----------------------------------------------------------------- audit / edits
@router.get("/audit")
def list_audit(db: DbSession, limit: int = 50) -> list[dict]:
    rows = db.execute(select(AuditLogModel).order_by(AuditLogModel.id.desc()).limit(limit)).scalars().all()
    return [
        {
            "id": r.id,
            "ts": r.ts.isoformat(),
            "actor": r.actor,
            "action": r.action_key,
            "status": r.status,
            "decision": r.decision,
            "edits": r.edits,
        }
        for r in rows
    ]


@router.get("/edits")
def list_edits(db: DbSession, limit: int = 50) -> list[dict]:
    rows = db.execute(select(EditLogModel).order_by(EditLogModel.id.desc()).limit(limit)).scalars().all()
    return [
        {
            "id": r.id,
            "ts": r.ts.isoformat(),
            "op": r.op,
            "target": r.target_rid,
            "actor": r.actor,
            "action": r.action_key,
            "payload": r.payload,
        }
        for r in rows
    ]
