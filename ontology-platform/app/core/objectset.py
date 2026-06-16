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
from app.core.tracing import tracer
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


def _visible_objects_by_rid(db: Session, rids: list[str], actor: Actor) -> dict[str, ObjectModel]:
    if not rids:
        return {}
    visibility_clause = _visibility_clause(db, actor)
    if visibility_clause is False:
        return {}

    rows = (
        db.execute(
            select(ObjectModel).where(
                ObjectModel.rid.in_(rids),
                ObjectModel.deleted.is_(False),
                visibility_clause,
            )
        )
        .scalars()
        .all()
    )
    return {row.rid: row for row in rows}


def _visible_links_of(db: Session, rid: str, actor: Actor) -> dict[str, list[str]]:
    rows = db.execute(select(LinkModel.link_type, LinkModel.to_rid).where(LinkModel.from_rid == rid)).all()
    target_rids = [to_rid for _, to_rid in rows]
    visible_targets = _visible_objects_by_rid(db, target_rids, actor)
    out: dict[str, list[str]] = {}
    for link_type, to_rid in rows:
        if to_rid in visible_targets:
            out.setdefault(link_type, []).append(to_rid)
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


def _visibility_clause(db: Session, actor: Actor, object_type: str | None = None):
    predicate = policy.object_visibility_predicate(actor, object_type)
    return predicate.to_sqlalchemy(db.get_bind().dialect.name)


def _base(db: Session, object_type: str, actor: Actor) -> list[dict]:
    visibility_clause = _visibility_clause(db, actor, object_type)
    if visibility_clause is False:
        return []

    rows = (
        db.execute(
            select(ObjectModel).where(
                ObjectModel.type == object_type,
                ObjectModel.deleted.is_(False),
                visibility_clause,
            )
        )
        .scalars()
        .all()
    )
    return [_materialize(db, o) for o in rows]


def _item_property_classification(db: Session, item: dict, prop: str) -> str:
    prop_classes = _property_classifications(db, item["type"])
    prop_classes.update(item["security"].get("derived_classifications", {}))
    return prop_classes.get(prop, "internal")


def _apply_filter(db: Session, items: list[dict], args: dict, actor: Actor) -> list[dict]:
    prop, operator, value = args.get("property"), args.get("operator", "eq"), args.get("value")
    if not isinstance(prop, str):
        return []
    out = []
    for it in items:
        if not policy.can_read_classification(actor, _item_property_classification(db, it, prop)):
            continue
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


def _apply_search(db: Session, items: list[dict], args: dict, actor: Actor) -> list[dict]:
    """Naive full-text fallback. Production routes this to the OpenSearch projection."""
    q = str(args.get("query", "")).lower()
    if not q:
        return items
    matched = []
    for it in items:
        prop_classes = _property_classifications(db, it["type"])
        prop_classes.update(it["security"].get("derived_classifications", {}))
        visible_props, _ = policy.redact_properties(actor, it["properties"], prop_classes)
        if q in str(visible_props).lower():
            matched.append(it)
    return matched


def _apply_traverse(db: Session, items: list[dict], args: dict, actor: Actor) -> list[dict]:
    """searchAround / pivotTo: follow a link to a new set of objects (deduped)."""
    link_type = args.get("linkType")
    if not isinstance(link_type, str):
        return []
    target_rids: list[str] = []
    seen: set[str] = set()
    for it in items:
        for to_rid in _links_of(db, it["rid"]).get(link_type, []):
            if to_rid in seen:
                continue
            seen.add(to_rid)
            target_rids.append(to_rid)
    if not target_rids:
        return []

    by_rid = {rid: _materialize(db, target) for rid, target in _visible_objects_by_rid(db, target_rids, actor).items()}
    return [by_rid[rid] for rid in target_rids if rid in by_rid]


def evaluate(db: Session, base_type: str, pipeline: list[ObjectSetOp], actor: Actor, limit: int) -> ObjectSetResult:
    with tracer.start_as_current_span("objectset.evaluate") as span:
        span.set_attribute("objectset.base_type", base_type)
        span.set_attribute("actor.id", actor.id)
        policy.install_database_policy_context(db, actor)
        items = _base(db, base_type, actor)
        for step in pipeline:
            if step.op == "filter":
                items = _apply_filter(db, items, step.args, actor)
            elif step.op == "search":
                items = _apply_search(db, items, step.args, actor)
            elif step.op in ("searchAround", "pivotTo"):
                items = _apply_traverse(db, items, step.args, actor)

        # ---- policy is part of evaluation, applied to the final set ----
        visible: list[ObjectOut] = []
        total_redactions = 0
        for it in items:
            if len(visible) >= limit:
                break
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
                    links=_visible_links_of(db, it["rid"], actor),
                    security=it["security"],
                    provenance=it["provenance"],
                )
            )
        span.set_attribute("objectset.result_count", len(visible))
        return ObjectSetResult(objects=visible, total=len(visible), redactions=total_redactions)
