"""ObjectSet evaluator (V3 ch.3.1).

A lazily-described, composable, permission-aware set of objects. The public API
exposes only ObjectSet; filter / search / searchAround / pivotTo are algebra
steps over it. Policy filtering (markings x grants + property redaction) is part
of evaluation —权限内生, not an application-layer afterthought.
"""

from __future__ import annotations

import time
from typing import Any

from sqlalchemy import String, cast, func, or_, select
from sqlalchemy.orm import Session

from app.core import policy
from app.core.provenance import public_object_provenance
from app.core.tracing import tracer
from app.models import (
    GraphLinkProjectionModel,
    LinkModel,
    ObjectModel,
    OutboxModel,
    ProjectionCheckpointModel,
    PropertyTypeModel,
)
from app.schemas import Actor, ObjectOut, ObjectSetOp, ObjectSetResult

ObjectSetItem = dict[str, Any]
GRAPH_TRAVERSAL_LAG_LIMIT_SECONDS = 300.0
GRAPH_TRAVERSAL_LATENCY_SLO_MS = 1000.0
GRAPH_TRAVERSAL_DEFAULT_EDGE_LIMIT = 1000


def _property_classifications(db: Session, object_type: str) -> dict[str, str]:
    rows = db.execute(
        select(PropertyTypeModel.key, PropertyTypeModel.classification).where(
            PropertyTypeModel.object_type_key == object_type
        )
    ).all()
    return {k: c for k, c in rows}


def _property_type_rows(db: Session, object_type: str) -> list[PropertyTypeModel]:
    return list(
        db.execute(select(PropertyTypeModel).where(PropertyTypeModel.object_type_key == object_type)).scalars().all()
    )


def _property_type(db: Session, object_type: str, prop: str) -> PropertyTypeModel | None:
    return db.execute(
        select(PropertyTypeModel).where(PropertyTypeModel.object_type_key == object_type, PropertyTypeModel.key == prop)
    ).scalar_one_or_none()


def _json_property_expr(prop: str, data_type: str):
    expr = ObjectModel.properties[prop]
    if data_type == "int":
        return expr.as_integer()
    if data_type == "float":
        return expr.as_float()
    if data_type == "bool":
        return expr.as_boolean()
    return expr.as_string()


def _object_metadata_select():
    return select(
        ObjectModel.rid,
        ObjectModel.tenant_key,
        ObjectModel.type,
        ObjectModel.primary_key,
        ObjectModel.security,
        ObjectModel.provenance,
    )


def _item_from_row(row: dict[str, Any]) -> ObjectSetItem:
    security = dict(row["security"] or {"classification": "internal"})
    security["effective_classification"] = security.get("classification", "internal")
    return {
        "rid": row["rid"],
        "tenant_key": row["tenant_key"],
        "type": row["type"],
        "primary_key": row["primary_key"],
        "security": security,
        "provenance": row["provenance"],
    }


def _links_of(db: Session, rid: str) -> dict[str, list[str]]:
    rows = db.execute(select(LinkModel.link_type, LinkModel.to_rid).where(LinkModel.from_rid == rid)).all()
    out: dict[str, list[str]] = {}
    for lt, to in rows:
        out.setdefault(lt, []).append(to)
    return out


def _visible_objects_by_rid(db: Session, rids: list[str], actor: Actor) -> dict[str, ObjectSetItem]:
    if not rids:
        return {}
    visibility_clause = _visibility_clause(db, actor)
    if visibility_clause is False:
        return {}
    visible_types = policy.tenant_visible_object_types(db, actor)
    if not visible_types:
        return {}

    rows = db.execute(
        _object_metadata_select().where(
            ObjectModel.rid.in_(rids),
            ObjectModel.type.in_(visible_types),
            ObjectModel.deleted.is_(False),
            visibility_clause,
        )
    ).mappings()
    return {str(row["rid"]): _item_from_row(dict(row)) for row in rows}


def _derived_stub(item: ObjectSetItem) -> ObjectModel:
    return ObjectModel(
        rid=item["rid"],
        tenant_key=item["tenant_key"],
        type=item["type"],
        primary_key=item["primary_key"],
        properties={},
        security=item["security"],
        provenance=item["provenance"],
    )


def _derived_values(db: Session, item: ObjectSetItem) -> dict[str, tuple[object, str, list[str]]]:
    from app.ontology.functions import DERIVED, DERIVED_EXPLAINERS

    values: dict[str, tuple[object, str, list[str]]] = {}
    stub = _derived_stub(item)
    for key, fn in DERIVED.items():
        object_type, property_key = key.split(".", 1)
        if object_type == item["type"]:
            explainer = DERIVED_EXPLAINERS.get(key)
            if explainer is not None:
                evaluation = explainer(db, stub)
                raw_compartments = evaluation.get("compartments", [])
                compartments = [str(item) for item in raw_compartments] if isinstance(raw_compartments, list) else []
                values[property_key] = (
                    evaluation.get("value"),
                    str(evaluation.get("classification", "internal")),
                    compartments,
                )
            else:
                value, classification = fn(db, stub)
                values[property_key] = (value, classification, [])
    return values


def _visible_links_of(db: Session, rid: str, actor: Actor) -> dict[str, list[str]]:
    visibility_clause = _visibility_clause(db, actor)
    visible_types = policy.tenant_visible_object_types(db, actor)
    if visibility_clause is False or not visible_types:
        return {}
    rows = db.execute(
        select(GraphLinkProjectionModel.link_type, GraphLinkProjectionModel.to_rid)
        .join(ObjectModel, ObjectModel.rid == GraphLinkProjectionModel.to_rid)
        .where(
            GraphLinkProjectionModel.tenant_key == actor.tenant_id,
            GraphLinkProjectionModel.from_rid == rid,
            GraphLinkProjectionModel.deleted.is_(False),
            ObjectModel.deleted.is_(False),
            ObjectModel.type.in_(visible_types),
            visibility_clause,
        )
        .order_by(GraphLinkProjectionModel.id)
    ).all()
    out: dict[str, list[str]] = {}
    for link_type, to_rid in rows:
        out.setdefault(str(link_type), []).append(str(to_rid))
    return out


def _materialize(db: Session, obj: ObjectModel) -> dict:
    """Stored properties + computed derived properties (with high-water security)."""
    from app.ontology.functions import DERIVED, DERIVED_EXPLAINERS  # lazy import to avoid cycles

    props = dict(obj.properties)
    security = dict(obj.security or {"classification": "internal"})
    # Object-level visibility uses the STORED classification. Derived properties
    # carry their own high-water markings and are gated at the property level,
    # so a sensitive riskScore can be hidden without hiding the Person.
    derived_levels: dict[str, str] = {}
    derived_markings: dict[str, dict[str, Any]] = {}
    for key, fn in DERIVED.items():
        dtype, dprop = key.split(".", 1)
        if dtype == obj.type:
            value, classification = fn(db, obj)
            explainer = DERIVED_EXPLAINERS.get(key)
            evaluation = explainer(db, obj) if explainer is not None else None
            raw_compartments = evaluation.get("compartments", []) if evaluation is not None else []
            compartments = [str(item) for item in raw_compartments] if isinstance(raw_compartments, list) else []
            props[dprop] = value
            derived_levels[dprop] = classification
            derived_markings[dprop] = {"classification": classification, "compartments": compartments}
    security["effective_classification"] = security.get("classification", "internal")
    security["derived_classifications"] = derived_levels
    security["derived_markings"] = derived_markings
    return {
        "rid": obj.rid,
        "type": obj.type,
        "primary_key": obj.primary_key,
        "properties": props,
        "security": security,
        "provenance": obj.provenance,
        "_obj": obj,
    }


def _visible_derived_security(security: dict[str, Any], actor: Actor) -> dict[str, Any]:
    visible_security = dict(security)
    derived_markings = security.get("derived_markings", {})
    derived_classifications = security.get("derived_classifications", {})
    visible_markings: dict[str, dict[str, Any]] = {}
    visible_classifications: dict[str, str] = {}
    if isinstance(derived_markings, dict):
        for property_key, marking in derived_markings.items():
            if not isinstance(property_key, str) or not isinstance(marking, dict):
                continue
            raw_compartments = marking.get("compartments", [])
            compartments = [str(item) for item in raw_compartments] if isinstance(raw_compartments, list) else []
            classification = str(marking.get("classification", "internal"))
            if policy.can_read_marking(actor, classification, compartments):
                visible_markings[property_key] = {"classification": classification, "compartments": compartments}
                visible_classifications[property_key] = classification
    elif isinstance(derived_classifications, dict):
        for property_key, classification in derived_classifications.items():
            if isinstance(property_key, str) and policy.can_read_classification(actor, str(classification)):
                visible_classifications[property_key] = str(classification)
    visible_security["derived_classifications"] = visible_classifications
    visible_security["derived_markings"] = visible_markings
    return visible_security


def _visibility_clause(db: Session, actor: Actor, object_type: str | None = None):
    predicate = policy.object_visibility_predicate(actor, object_type)
    return predicate.to_sqlalchemy(db.get_bind().dialect.name)


def _base(db: Session, object_type: str, actor: Actor) -> list[ObjectSetItem]:
    if not policy.tenant_can_use_object_type(db, actor, object_type):
        return []
    visibility_clause = _visibility_clause(db, actor, object_type)
    if visibility_clause is False:
        return []

    rows = db.execute(
        _object_metadata_select().where(
            ObjectModel.type == object_type,
            ObjectModel.deleted.is_(False),
            visibility_clause,
        )
    ).mappings()
    return [_item_from_row(dict(row)) for row in rows]


def _item_property_classification(db: Session, item: dict, prop: str) -> str:
    prop_type = _property_type(db, item["type"], prop)
    if prop_type is not None:
        return prop_type.classification
    return "internal"


def _operator_clause(expr, operator: str, value: Any):
    if operator == "eq":
        return expr == value
    if operator == "neq":
        return or_(expr.is_(None), expr != value)
    if operator == "gt":
        return expr > value
    if operator == "lt":
        return expr < value
    if operator == "contains":
        return cast(expr, String).contains(str(value))
    return False


def _matches_operator(actual: object, operator: str, value: object) -> bool:
    if operator == "eq":
        return actual == value
    if operator == "neq":
        return actual != value
    if operator == "gt":
        return actual is not None and actual > value  # type: ignore[operator]
    if operator == "lt":
        return actual is not None and actual < value  # type: ignore[operator]
    if operator == "contains":
        return actual is not None and str(value) in str(actual)
    return False


def _apply_filter(db: Session, items: list[ObjectSetItem], args: dict, actor: Actor) -> list[ObjectSetItem]:
    prop, operator, value = args.get("property"), args.get("operator", "eq"), args.get("value")
    if not isinstance(prop, str):
        return []
    matched_rids: set[str] = set()
    for object_type in {item["type"] for item in items}:
        prop_type = _property_type(db, object_type, prop)
        if prop_type is None or not policy.can_read_classification(actor, prop_type.classification):
            continue
        type_items = [item for item in items if item["type"] == object_type]
        if prop_type.write_mode == "derived":
            for item in type_items:
                derived = _derived_values(db, item).get(prop)
                if (
                    derived is not None
                    and policy.can_read_marking(actor, derived[1], derived[2])
                    and _matches_operator(derived[0], str(operator), value)
                ):
                    matched_rids.add(str(item["rid"]))
            continue
        clause = _operator_clause(_json_property_expr(prop, prop_type.data_type), str(operator), value)
        if clause is False:
            continue
        matched_rids.update(
            db.execute(
                select(ObjectModel.rid).where(
                    ObjectModel.rid.in_([item["rid"] for item in type_items]),
                    clause,
                )
            ).scalars()
        )
    return [item for item in items if item["rid"] in matched_rids]


def _apply_search(db: Session, items: list[ObjectSetItem], args: dict, actor: Actor) -> list[ObjectSetItem]:
    """Naive full-text fallback. Production routes this to the OpenSearch projection."""
    q = str(args.get("query", "")).lower()
    if not q:
        return items
    matched_rids: set[str] = set()
    for object_type in {item["type"] for item in items}:
        type_items = [item for item in items if item["type"] == object_type]
        visible_props = [
            row
            for row in _property_type_rows(db, object_type)
            if row.write_mode != "derived" and policy.can_read_classification(actor, row.classification)
        ]
        search_clauses = [
            func.lower(cast(_json_property_expr(row.key, row.data_type), String)).contains(q) for row in visible_props
        ]
        if search_clauses:
            matched_rids.update(
                db.execute(
                    select(ObjectModel.rid).where(
                        ObjectModel.rid.in_([item["rid"] for item in type_items]),
                        or_(*search_clauses),
                    )
                ).scalars()
            )
        for item in type_items:
            for value, classification, compartments in _derived_values(db, item).values():
                if policy.can_read_marking(actor, classification, compartments) and q in str(value).lower():
                    matched_rids.add(str(item["rid"]))
    return [item for item in items if item["rid"] in matched_rids]


def _apply_traverse(
    db: Session, items: list[ObjectSetItem], args: dict, actor: Actor
) -> tuple[list[ObjectSetItem], dict[str, Any]]:
    """searchAround / pivotTo: follow a link to a new set of objects (deduped)."""
    started = time.perf_counter()
    edge_limit = _graph_traversal_edge_limit(args)
    link_type = args.get("linkType")
    if not isinstance(link_type, str):
        return [], _traversal_plan(
            "invalid",
            "",
            len(items),
            0,
            0,
            _graph_projection_lag_seconds(db),
            _elapsed_ms(started),
            edge_limit,
        )
    input_rids = [str(item["rid"]) for item in items]
    freshness = _graph_projection_freshness(db)
    if not input_rids:
        return [], _traversal_plan(
            "graph_link_projection",
            link_type,
            0,
            0,
            0,
            freshness["lag_seconds"],
            _elapsed_ms(started),
            edge_limit,
            checkpoint_last_outbox_id=freshness["checkpoint_last_outbox_id"],
            pending_graph_outbox_id=freshness["pending_graph_outbox_id"],
        )
    if freshness["blocked"]:
        return [], _traversal_plan(
            "graph_link_projection",
            link_type,
            len(input_rids),
            0,
            0,
            freshness["lag_seconds"],
            _elapsed_ms(started),
            edge_limit,
            blocked=True,
            block_reason=freshness["block_reason"],
            checkpoint_last_outbox_id=freshness["checkpoint_last_outbox_id"],
            pending_graph_outbox_id=freshness["pending_graph_outbox_id"],
        )
    visibility_clause = _visibility_clause(db, actor)
    visible_types = policy.tenant_visible_object_types(db, actor)
    if visibility_clause is False or not visible_types:
        return [], _traversal_plan(
            "graph_link_projection",
            link_type,
            len(input_rids),
            0,
            0,
            freshness["lag_seconds"],
            _elapsed_ms(started),
            edge_limit,
            checkpoint_last_outbox_id=freshness["checkpoint_last_outbox_id"],
            pending_graph_outbox_id=freshness["pending_graph_outbox_id"],
        )
    visibility_filter: Any = visibility_clause
    rows = (
        db.execute(
            select(
                GraphLinkProjectionModel.from_rid.label("from_rid"),
                ObjectModel.rid.label("rid"),
                ObjectModel.tenant_key.label("tenant_key"),
                ObjectModel.type.label("type"),
                ObjectModel.primary_key.label("primary_key"),
                ObjectModel.security.label("security"),
                ObjectModel.provenance.label("provenance"),
            )
            .join(ObjectModel, ObjectModel.rid == GraphLinkProjectionModel.to_rid)
            .where(
                GraphLinkProjectionModel.tenant_key == actor.tenant_id,
                GraphLinkProjectionModel.from_rid.in_(input_rids),
                GraphLinkProjectionModel.link_type == link_type,
                GraphLinkProjectionModel.deleted.is_(False),
                ObjectModel.deleted.is_(False),
                ObjectModel.type.in_(visible_types),
                visibility_filter,
            )
            .order_by(GraphLinkProjectionModel.id)
            .limit(edge_limit + 1)
        )
        .mappings()
        .all()
    )
    truncated = len(rows) > edge_limit
    if truncated:
        return [], _traversal_plan(
            "graph_link_projection",
            link_type,
            len(input_rids),
            edge_limit,
            0,
            freshness["lag_seconds"],
            _elapsed_ms(started),
            edge_limit,
            blocked=True,
            block_reason="fanout_limit_exceeded",
            truncated=True,
            checkpoint_last_outbox_id=freshness["checkpoint_last_outbox_id"],
            pending_graph_outbox_id=freshness["pending_graph_outbox_id"],
        )
    rows = rows[:edge_limit]
    targets_by_from: dict[str, list[ObjectSetItem]] = {}
    for row in rows:
        targets_by_from.setdefault(str(row["from_rid"]), []).append(_item_from_row(dict(row)))

    result: list[ObjectSetItem] = []
    seen_targets: set[str] = set()
    for from_rid in input_rids:
        for target in targets_by_from.get(from_rid, []):
            if target["rid"] in seen_targets:
                continue
            seen_targets.add(str(target["rid"]))
            result.append(target)
    return result, _traversal_plan(
        "graph_link_projection",
        link_type,
        len(input_rids),
        len(rows),
        len(result),
        freshness["lag_seconds"],
        _elapsed_ms(started),
        edge_limit,
        truncated=truncated,
        checkpoint_last_outbox_id=freshness["checkpoint_last_outbox_id"],
        pending_graph_outbox_id=freshness["pending_graph_outbox_id"],
    )


def _graph_projection_lag_seconds(db: Session) -> float:
    checkpoint = db.get(ProjectionCheckpointModel, "graph_links")
    if checkpoint is None:
        return 0.0
    return max(0.0, float(checkpoint.lag_seconds or 0.0))


def _graph_projection_freshness(db: Session) -> dict[str, Any]:
    checkpoint = db.get(ProjectionCheckpointModel, "graph_links")
    if checkpoint is None:
        return {
            "blocked": True,
            "block_reason": "projection_checkpoint_missing",
            "lag_seconds": 0.0,
            "checkpoint_last_outbox_id": 0,
            "pending_graph_outbox_id": _pending_graph_outbox_id(db, 0),
        }
    last_outbox_id = int(checkpoint.last_outbox_id or 0)
    pending_graph_outbox_id = _pending_graph_outbox_id(db, last_outbox_id)
    lag_seconds = max(0.0, float(checkpoint.lag_seconds or 0.0))
    if pending_graph_outbox_id is not None:
        return {
            "blocked": True,
            "block_reason": "projection_checkpoint_stale",
            "lag_seconds": lag_seconds,
            "checkpoint_last_outbox_id": last_outbox_id,
            "pending_graph_outbox_id": pending_graph_outbox_id,
        }
    if lag_seconds > GRAPH_TRAVERSAL_LAG_LIMIT_SECONDS:
        return {
            "blocked": True,
            "block_reason": "projection_lag_exceeded",
            "lag_seconds": lag_seconds,
            "checkpoint_last_outbox_id": last_outbox_id,
            "pending_graph_outbox_id": None,
        }
    return {
        "blocked": False,
        "block_reason": None,
        "lag_seconds": lag_seconds,
        "checkpoint_last_outbox_id": last_outbox_id,
        "pending_graph_outbox_id": None,
    }


def _pending_graph_outbox_id(db: Session, after_outbox_id: int) -> int | None:
    rows = db.execute(
        select(OutboxModel.id, OutboxModel.payload)
        .where(OutboxModel.id > after_outbox_id, OutboxModel.topic == "ontology.edits.applied")
        .order_by(OutboxModel.id)
    ).all()
    for outbox_id, payload in rows:
        if _payload_has_graph_edit(payload):
            return int(outbox_id)
    return None


def _payload_has_graph_edit(payload: dict[str, Any]) -> bool:
    edits = payload.get("edits", []) if isinstance(payload, dict) else []
    return any(isinstance(edit, dict) and edit.get("op") in {"link", "unlink"} for edit in edits)


def _traversal_plan(
    source: str,
    link_type: str,
    input_count: int,
    edge_count: int,
    visible_count: int,
    projection_lag_seconds: float,
    traversal_latency_ms: float,
    edge_limit: int,
    blocked: bool = False,
    block_reason: str | None = None,
    truncated: bool = False,
    checkpoint_last_outbox_id: int = 0,
    pending_graph_outbox_id: int | None = None,
) -> dict[str, Any]:
    plan: dict[str, Any] = {
        "source": source,
        "link_type": link_type,
        "input_count": input_count,
        "edge_count": edge_count,
        "visible_count": visible_count,
        "projection_lag_seconds": projection_lag_seconds,
        "projection_lag_limit_seconds": GRAPH_TRAVERSAL_LAG_LIMIT_SECONDS,
        "traversal_latency_ms": traversal_latency_ms,
        "latency_slo_ms": GRAPH_TRAVERSAL_LATENCY_SLO_MS,
        "latency_slo_met": traversal_latency_ms <= GRAPH_TRAVERSAL_LATENCY_SLO_MS,
        "edge_limit": edge_limit,
        "truncated": truncated,
        "blocked": blocked,
        "checkpoint_last_outbox_id": checkpoint_last_outbox_id,
    }
    if block_reason is not None:
        plan["block_reason"] = block_reason
    if pending_graph_outbox_id is not None:
        plan["pending_graph_outbox_id"] = pending_graph_outbox_id
    return plan


def _elapsed_ms(started: float) -> float:
    return round(max(0.0, (time.perf_counter() - started) * 1000.0), 3)


def _graph_traversal_edge_limit(args: dict) -> int:
    raw_limit = args.get("maxEdges", GRAPH_TRAVERSAL_DEFAULT_EDGE_LIMIT)
    if not isinstance(raw_limit, int) or isinstance(raw_limit, bool):
        return GRAPH_TRAVERSAL_DEFAULT_EDGE_LIMIT
    return max(1, min(raw_limit, GRAPH_TRAVERSAL_DEFAULT_EDGE_LIMIT))


def _visible_stored_properties(
    db: Session,
    item: ObjectSetItem,
    actor: Actor,
    property_rows: list[PropertyTypeModel],
) -> tuple[dict[str, Any], int]:
    visible_rows = [
        row
        for row in property_rows
        if row.write_mode != "derived" and policy.can_read_classification(actor, row.classification)
    ]
    redactions = sum(
        1
        for row in property_rows
        if row.write_mode != "derived" and not policy.can_read_classification(actor, row.classification)
    )
    if not visible_rows:
        return {}, redactions

    columns = [
        _json_property_expr(row.key, row.data_type).label(f"prop_{index}") for index, row in enumerate(visible_rows)
    ]
    values = db.execute(select(*columns).where(ObjectModel.rid == item["rid"])).one()
    properties: dict[str, Any] = {}
    for row, value in zip(visible_rows, values, strict=False):
        if value is not None:
            properties[row.key] = value
    return properties, redactions


def _visible_properties_and_security(
    db: Session, item: ObjectSetItem, actor: Actor
) -> tuple[dict[str, Any], int, dict[str, Any]]:
    property_rows = _property_type_rows(db, item["type"])
    properties, redactions = _visible_stored_properties(db, item, actor, property_rows)
    security = dict(item["security"])
    derived_levels: dict[str, str] = {}
    derived_markings: dict[str, dict[str, Any]] = {}
    for property_key, (value, classification, compartments) in _derived_values(db, item).items():
        if policy.can_read_marking(actor, classification, compartments):
            properties[property_key] = value
            derived_levels[property_key] = classification
            derived_markings[property_key] = {"classification": classification, "compartments": compartments}
        else:
            redactions += 1
    security["derived_classifications"] = derived_levels
    security["derived_markings"] = derived_markings
    return properties, redactions, security


def evaluate(db: Session, base_type: str, pipeline: list[ObjectSetOp], actor: Actor, limit: int) -> ObjectSetResult:
    with tracer.start_as_current_span("objectset.evaluate") as span:
        span.set_attribute("objectset.base_type", base_type)
        span.set_attribute("actor.id", actor.id)
        policy.install_database_policy_context(db, actor)
        items = _base(db, base_type, actor)
        traversal_plans: list[dict[str, Any]] = []
        for step in pipeline:
            if step.op == "filter":
                items = _apply_filter(db, items, step.args, actor)
            elif step.op == "search":
                items = _apply_search(db, items, step.args, actor)
            elif step.op in ("searchAround", "pivotTo"):
                items, traversal_plan = _apply_traverse(db, items, step.args, actor)
                traversal_plans.append(traversal_plan)

        # ---- policy is part of evaluation, applied to the final set ----
        visible: list[ObjectOut] = []
        total_redactions = 0
        for it in items:
            if len(visible) >= limit:
                break
            props, redactions, security = _visible_properties_and_security(db, it, actor)
            total_redactions += redactions
            visible.append(
                ObjectOut(
                    rid=it["rid"],
                    type=it["type"],
                    primary_key=it["primary_key"],
                    properties=props,
                    links=_visible_links_of(db, it["rid"], actor),
                    security=security,
                    provenance=public_object_provenance(it["provenance"], actor),
                )
            )
        span.set_attribute("objectset.result_count", len(visible))
        return ObjectSetResult(
            objects=visible,
            total=len(visible),
            redactions=total_redactions,
            plan={"traversals": traversal_plans} if traversal_plans else {},
        )
