"""ObjectSet evaluator (V3 ch.3.1).

A lazily-described, composable, permission-aware set of objects. The public API
exposes only ObjectSet; filter / search / searchAround / pivotTo are algebra
steps over it. Policy filtering (markings x grants + property redaction) is part
of evaluation —权限内生, not an application-layer afterthought.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import policy
from app.models import LinkModel, ObjectModel, PropertyTypeModel
from app.schemas import Actor, ObjectOut, ObjectSetOp, ObjectSetResult


def _property_classifications(db: Session, object_type: str) -> dict[str, str]:
    rows = db.execute(
        select(PropertyTypeModel.key, PropertyTypeModel.classification).where(
            PropertyTypeModel.object_type_key == object_type
        )
    ).all()
    return {k: c for k, c in rows}


def _links_of(db: Session, rid: str) -> dict[str, list[str]]:
    rows = db.execute(select(LinkModel.link_type, LinkModel.to_rid).where(LinkModel.from_rid == rid)).all()
    out: dict[str, list[str]] = {}
    for lt, to in rows:
        out.setdefault(lt, []).append(to)
    return out


def _materialize(db: Session, obj: ObjectModel) -> dict:
    """Stored properties + computed derived properties (with high-water security)."""
    from app.ontology.functions import DERIVED  # lazy import to avoid cycles

    props = dict(obj.properties)
    security = dict(obj.security or {"classification": "internal"})
    # Object-level visibility uses the STORED classification. Derived properties
    # carry their own (high-water) classification and are gated at the property
    # level by redact_properties — so a derived 'confidential' riskScore is hidden
    # from a lower-cleared actor without hiding the whole (internal) Person.
    derived_levels: dict[str, str] = {}
    for key, fn in DERIVED.items():
        dtype, dprop = key.split(".", 1)
        if dtype == obj.type:
            value, classification = fn(db, obj)
            props[dprop] = value
            derived_levels[dprop] = classification
    security["effective_classification"] = security.get("classification", "internal")
    security["derived_classifications"] = derived_levels
    return {
        "rid": obj.rid,
        "type": obj.type,
        "primary_key": obj.primary_key,
        "properties": props,
        "security": security,
        "provenance": obj.provenance,
        "_obj": obj,
    }


def _base(db: Session, object_type: str) -> list[dict]:
    rows = (
        db.execute(select(ObjectModel).where(ObjectModel.type == object_type, ObjectModel.deleted.is_(False)))
        .scalars()
        .all()
    )
    return [_materialize(db, o) for o in rows]


def _apply_filter(items: list[dict], args: dict) -> list[dict]:
    prop, operator, value = args.get("property"), args.get("operator", "eq"), args.get("value")
    if not isinstance(prop, str):
        return []
    out = []
    for it in items:
        actual = it["properties"].get(prop)
        if operator == "eq" and actual == value:
            out.append(it)
        elif operator == "neq" and actual != value:
            out.append(it)
        elif operator == "gt" and actual is not None and actual > value:
            out.append(it)
        elif operator == "lt" and actual is not None and actual < value:
            out.append(it)
        elif operator == "contains" and actual is not None and str(value) in str(actual):
            out.append(it)
    return out


def _apply_search(items: list[dict], args: dict) -> list[dict]:
    """Naive full-text fallback. Production routes this to the OpenSearch projection."""
    q = str(args.get("query", "")).lower()
    if not q:
        return items
    return [it for it in items if q in str(it["properties"]).lower()]


def _apply_traverse(db: Session, items: list[dict], args: dict) -> list[dict]:
    """searchAround / pivotTo: follow a link to a new set of objects (deduped)."""
    link_type = args.get("linkType")
    if not isinstance(link_type, str):
        return []
    seen: set[str] = set()
    out: list[dict] = []
    for it in items:
        for to_rid in _links_of(db, it["rid"]).get(link_type, []):
            if to_rid in seen:
                continue
            seen.add(to_rid)
            target = db.get(ObjectModel, to_rid)
            if target and not target.deleted:
                out.append(_materialize(db, target))
    return out


def evaluate(db: Session, base_type: str, pipeline: list[ObjectSetOp], actor: Actor, limit: int) -> ObjectSetResult:
    items = _base(db, base_type)
    for step in pipeline:
        if step.op == "filter":
            items = _apply_filter(items, step.args)
        elif step.op == "search":
            items = _apply_search(items, step.args)
        elif step.op in ("searchAround", "pivotTo"):
            items = _apply_traverse(db, items, step.args)

    # ---- policy is part of evaluation, applied to the final set ----
    visible: list[ObjectOut] = []
    total_redactions = 0
    for it in items[:limit]:
        sec = it["security"]
        eff = {
            "classification": sec.get("effective_classification", sec.get("classification", "internal")),
            "compartments": sec.get("compartments", []),
        }
        if not policy.can_see_object(actor, it["type"], eff):
            continue
        prop_classes = _property_classifications(db, it["type"])
        prop_classes.update(it["security"].get("derived_classifications", {}))  # computed high-water
        props, redactions = policy.redact_properties(actor, it["properties"], prop_classes)
        total_redactions += redactions
        visible.append(
            ObjectOut(
                rid=it["rid"],
                type=it["type"],
                primary_key=it["primary_key"],
                properties=props,
                links=_links_of(db, it["rid"]),
                security=it["security"],
                provenance=it["provenance"],
            )
        )
    return ObjectSetResult(objects=visible, total=len(visible), redactions=total_redactions)
