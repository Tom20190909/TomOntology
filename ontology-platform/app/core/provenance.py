"""Explain materialized property provenance without exposing raw row data."""

from __future__ import annotations

import datetime as dt
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import policy
from app.models import EditLogModel, MappingSpecModel, ObjectModel, RawBatchModel, RawQualityDecisionModel, RawRowModel
from app.schemas import Actor


def public_object_provenance(provenance: dict[str, Any], actor: Actor | None = None) -> dict[str, Any]:
    if provenance.get("kind") != "rule_conclusion":
        return provenance
    _, has_hidden_dependencies = _visible_dependency_facts(provenance.get("dependency_facts", []), actor)
    return {
        key: value
        for key, value in provenance.items()
        if key
        in {
            "kind",
            "rule_key",
            "rule_version",
            "person_rid",
            "derived_property",
            "derived_rule_version",
            "risk_score",
            "threshold",
            "evaluated_at",
        }
    } | {"has_hidden_dependencies": has_hidden_dependencies}


def explain_derived_property(
    db: Session,
    obj: ObjectModel,
    property_key: str,
    actor: Actor | None = None,
) -> dict[str, Any] | None:
    from app.ontology.functions import DERIVED_EXPLAINERS

    key = f"{obj.type}.{property_key}"
    explainer = DERIVED_EXPLAINERS.get(key)
    if explainer is None:
        return None
    evaluation = explainer(db, obj)
    visible_facts, has_hidden_dependencies = _visible_dependency_facts(
        evaluation.get("dependency_facts", []),
        actor,
    )
    derived = {
        key: value
        for key, value in evaluation.items()
        if key in {"function", "rule_version", "classification", "compartments"}
    }
    derived["evaluated_at"] = evaluation.get("evaluated_at") or dt.datetime.now(dt.UTC)
    derived["dependency_facts"] = visible_facts
    derived["has_hidden_dependencies"] = has_hidden_dependencies
    return {
        "rid": obj.rid,
        "property": property_key,
        "kind": "derived",
        "derived": derived,
    }


def _visible_dependency_facts(raw_facts: Any, actor: Actor | None) -> tuple[list[dict[str, Any]], bool]:
    if not isinstance(raw_facts, list):
        return [], False
    visible: list[dict[str, Any]] = []
    hidden = False
    for raw_fact in raw_facts:
        if not isinstance(raw_fact, dict):
            hidden = True
            continue
        if actor is None or _can_see_dependency_fact(actor, raw_fact):
            visible.append(raw_fact)
        else:
            hidden = True
    return visible, hidden


def _can_see_dependency_fact(actor: Actor, fact: dict[str, Any]) -> bool:
    target_type = fact.get("target_type")
    classification = fact.get("classification", "internal")
    raw_compartments = fact.get("compartments", [])
    compartments = [str(item) for item in raw_compartments] if isinstance(raw_compartments, list) else []
    if not isinstance(target_type, str):
        return policy.can_read_marking(actor, str(classification), compartments)
    return policy.can_see_object(
        actor,
        target_type,
        {"classification": str(classification), "compartments": compartments},
    )


def explain_rule_conclusion(db: Session, obj: ObjectModel, actor: Actor) -> dict[str, Any] | None:
    provenance = obj.provenance or {}
    if provenance.get("kind") != "rule_conclusion":
        return None
    visible_facts, has_hidden_dependencies = _visible_dependency_facts(
        provenance.get("dependency_facts", []),
        actor,
    )
    return {
        "rid": obj.rid,
        "type": obj.type,
        "kind": "rule_conclusion",
        "rule": {"key": provenance.get("rule_key"), "version": provenance.get("rule_version")},
        "derived_input": {
            "property": provenance.get("derived_property"),
            "rule_version": provenance.get("derived_rule_version"),
            "risk_score": provenance.get("risk_score"),
            "threshold": provenance.get("threshold"),
        },
        "evaluated_at": provenance.get("evaluated_at"),
        "dependency_facts": visible_facts,
        "has_hidden_dependencies": has_hidden_dependencies,
    }


def explain_materialized_property(db: Session, obj: ObjectModel, property_key: str) -> dict[str, Any] | None:
    if property_key not in obj.properties:
        return None
    provenance = obj.provenance or {}
    required = {
        "mapping_id",
        "mapping_hash",
        "source_key",
        "source_version",
        "batch_key",
        "row_id",
        "row_ordinal",
        "rule_version",
        "quality_decision_id",
    }
    if any(key not in provenance for key in required):
        return None

    batch = db.get(RawBatchModel, provenance["batch_key"])
    row = db.get(RawRowModel, provenance["row_id"])
    decision = db.get(RawQualityDecisionModel, provenance["quality_decision_id"])
    mapping_spec = db.get(MappingSpecModel, provenance["mapping_hash"])
    if batch is None or row is None or decision is None or mapping_spec is None:
        return None
    if row.batch_key != batch.key or row.ordinal != provenance["row_ordinal"]:
        return None
    if (
        decision.batch_key != batch.key
        or decision.row_id != row.id
        or decision.rule_version != provenance["rule_version"]
    ):
        return None

    materializing_edit = (
        db.execute(
            select(EditLogModel)
            .where(EditLogModel.op == "create", EditLogModel.target_rid == obj.rid)
            .order_by(EditLogModel.id.desc())
            .limit(1)
        )
        .scalars()
        .first()
    )

    return {
        "rid": obj.rid,
        "property": property_key,
        "kind": "materialized",
        "mapping": {"id": provenance["mapping_id"], "hash": provenance["mapping_hash"]},
        "property_mapping": _property_mapping(mapping_spec.spec, property_key),
        "source": {"key": provenance["source_key"], "version": provenance["source_version"]},
        "raw_batch": {
            "key": batch.key,
            "source_key": batch.source_key,
            "source_version": batch.source_version,
            "status": batch.status,
            "created_at": batch.created_at,
        },
        "raw_row": {
            "id": row.id,
            "batch_key": row.batch_key,
            "source_key": row.source_key,
            "ordinal": row.ordinal,
            "status": row.status,
            "created_at": row.created_at,
        },
        "quality_decision": {
            "id": decision.id,
            "status": decision.status,
            "rule_version": decision.rule_version,
            "failed_rules": decision.failed_rules,
            "decided_by": decision.decided_by,
            "decided_at": decision.decided_at,
        },
        "materialized_at": materializing_edit.ts if materializing_edit is not None else None,
    }


def _property_mapping(mapping_spec: dict[str, Any], property_key: str) -> dict[str, Any]:
    properties = mapping_spec.get("properties", {})
    if not isinstance(properties, dict):
        return {}
    property_spec = properties.get(property_key, {})
    if not isinstance(property_spec, dict):
        return {}
    return {
        key: value
        for key, value in property_spec.items()
        if key in {"from", "write_mode", "classification", "confidence"} and value is not None
    }
