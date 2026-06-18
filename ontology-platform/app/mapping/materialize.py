"""Mapping materialization for raw landing rows."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import edits as E
from app.core.edits import Edit
from app.core.policy import high_water_mark
from app.mapping.validate import MappingValidationError, validate_mapping
from app.models import (
    MappingSpecModel,
    ObjectModel,
    PropertyTypeModel,
    RawBatchModel,
    RawQualityDecisionModel,
    RawRowModel,
    SourceRegistryModel,
)


def materialize_clean_rows(
    db: Session,
    batch_key: str,
    rule_version: str,
    mapping: dict[str, Any],
    *,
    tenant_key: str = "default",
) -> list[Edit]:
    try:
        validate_mapping(db, mapping)
    except MappingValidationError as exc:
        raise ValueError(f"mapping validation failed: {'; '.join(exc.errors)}") from exc

    batch = db.get(RawBatchModel, batch_key)
    if batch is None:
        raise ValueError(f"raw batch not found: {batch_key}")
    if batch.status != "landed":
        raise ValueError("materialization requires a landed raw batch")
    source_key = mapping.get("source")
    if source_key != batch.source_key:
        raise ValueError("mapping source does not match raw batch source")
    if mapping.get("links"):
        raise ValueError("link materialization is not implemented in this increment")

    decisions = _quality_decisions(db, batch_key, rule_version, batch.row_count)
    decision_by_ordinal = {decision.row_ordinal: decision for decision in decisions}
    rows = (
        db.execute(select(RawRowModel).where(RawRowModel.batch_key == batch_key).order_by(RawRowModel.ordinal))
        .scalars()
        .all()
    )
    source = db.get(SourceRegistryModel, batch.source_key)
    source_classification = source.classification if source is not None else "internal"
    mapping_hash = _mapping_hash(mapping)
    mapping_spec = _mapping_spec(mapping)
    target_type = str(mapping["target_type"])

    edits: list[Edit] = []
    er_candidates: list[dict[str, Any]] = []
    pending_creates: list[dict[str, Any]] = []
    for row in rows:
        decision = decision_by_ordinal.get(row.ordinal)
        if decision is None:
            raise ValueError("quality decisions must cover every raw row before materialization")
        if decision.status != "clean":
            continue
        if row.status != "landed":
            raise ValueError("materialization requires landed raw rows")

        primary_key = _extract_mapping(row.data, mapping["primary_key"], require_values=True)
        properties = _extract_properties(row.data, mapping.get("properties", {}))
        primary_match = _find_object_by_primary_key(db, tenant_key, target_type, primary_key)
        if primary_match is not None:
            if _properties_match(primary_match, properties):
                continue
            raise ValueError(f"strong identity conflict: {primary_match.rid}")

        rid = _deterministic_rid(tenant_key, target_type, primary_key)
        existing = db.get(ObjectModel, rid)
        if existing is not None:
            if existing.primary_key == primary_key and _properties_match(existing, properties):
                continue
            raise ValueError(f"materialized object conflict: {rid}")

        edits.append(
            E.create(
                target_type,
                primary_key=primary_key,
                properties=properties,
                security={"classification": _object_classification(db, source_classification, mapping)},
                provenance={
                    "mapping_id": mapping["id"],
                    "mapping_hash": mapping_hash,
                    "source_key": batch.source_key,
                    "source_version": batch.source_version,
                    "batch_key": batch.key,
                    "row_id": row.id,
                    "row_ordinal": row.ordinal,
                    "rule_version": rule_version,
                    "quality_decision_id": decision.id,
                },
                rid=rid,
            )
        )
        er_candidates.extend(
            _weak_email_candidates(db, tenant_key, target_type, primary_key, properties, rid, pending_creates)
        )
        pending_creates.append(
            {
                "rid": rid,
                "tenant_key": tenant_key,
                "target_type": target_type,
                "primary_key": primary_key,
                "properties": properties,
            }
        )
    if edits and db.get(MappingSpecModel, mapping_hash) is None:
        edits.insert(
            0,
            E.record_mapping_spec(str(mapping["id"]), mapping_hash, batch.source_key, target_type, mapping_spec),
        )
    if er_candidates:
        edits.append(E.record_er_candidates(er_candidates))
    return edits


def _quality_decisions(
    db: Session,
    batch_key: str,
    rule_version: str,
    expected_count: int,
) -> list[RawQualityDecisionModel]:
    decisions = (
        db.execute(
            select(RawQualityDecisionModel)
            .where(
                RawQualityDecisionModel.batch_key == batch_key,
                RawQualityDecisionModel.rule_version == rule_version,
            )
            .order_by(RawQualityDecisionModel.row_ordinal)
        )
        .scalars()
        .all()
    )
    if not decisions:
        raise ValueError("quality decisions are required before materialization")
    if len(decisions) != expected_count:
        raise ValueError("quality decisions must cover every raw row before materialization")
    return list(decisions)


def _extract_mapping(
    data: dict[str, Any],
    mapping: dict[str, Any],
    *,
    require_values: bool,
) -> dict[str, Any]:
    extracted: dict[str, Any] = {}
    for key, expr in mapping.items():
        if not isinstance(expr, str):
            raise ValueError(f"mapping expression for {key} must be a string")
        value = _extract_path(data, expr)
        if require_values and (value is None or value == ""):
            raise ValueError(f"mapping expression for {key} resolved to an empty value")
        extracted[str(key)] = value
    return extracted


def _extract_properties(data: dict[str, Any], properties: object) -> dict[str, Any]:
    if not isinstance(properties, dict):
        raise ValueError("properties must be a mapping")
    specs: dict[str, Any] = {}
    for key, spec in properties.items():
        if not isinstance(spec, dict):
            raise ValueError(f"property {key} mapping must be an object")
        expr = spec.get("from")
        if not isinstance(expr, str):
            raise ValueError(f"property {key} requires from expression")
        specs[str(key)] = expr
    return _extract_mapping(data, specs, require_values=False)


def _extract_path(data: dict[str, Any], expr: str) -> Any:
    if not expr.startswith("$.") or expr == "$.":
        raise ValueError(f"unsupported mapping expression: {expr}")
    current: Any = data
    for segment in expr[2:].split("."):
        if not isinstance(current, dict) or segment not in current:
            raise ValueError(f"mapping expression not found: {expr}")
        current = current[segment]
    return current


def _find_object_by_primary_key(
    db: Session, tenant_key: str, target_type: str, primary_key: dict[str, Any]
) -> ObjectModel | None:
    rows = db.execute(
        select(ObjectModel).where(
            ObjectModel.tenant_key == tenant_key,
            ObjectModel.type == target_type,
            ObjectModel.deleted.is_(False),
        )
    )
    for obj in rows.scalars():
        if obj.primary_key == primary_key:
            return obj
    return None


def _properties_match(obj: ObjectModel, properties: dict[str, Any]) -> bool:
    return all(obj.properties.get(key) == value for key, value in properties.items())


def _weak_email_candidates(
    db: Session,
    tenant_key: str,
    target_type: str,
    primary_key: dict[str, Any],
    properties: dict[str, Any],
    right_rid: str,
    pending_creates: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    if target_type != "Person":
        return []
    email = properties.get("email")
    if not isinstance(email, str) or not email:
        return []
    normalized = email.strip().lower()
    rows = db.execute(
        select(ObjectModel).where(
            ObjectModel.tenant_key == tenant_key,
            ObjectModel.type == target_type,
            ObjectModel.deleted.is_(False),
        )
    )
    candidates: list[dict[str, Any]] = []
    for obj in rows.scalars():
        if obj.primary_key == primary_key:
            continue
        existing_email = obj.properties.get("email")
        if isinstance(existing_email, str) and existing_email.strip().lower() == normalized:
            candidates.append(_weak_email_candidate(target_type, obj.rid, right_rid, obj.properties, properties))
    for pending in pending_creates:
        if (
            pending.get("tenant_key") != tenant_key
            or pending.get("target_type") != target_type
            or pending.get("primary_key") == primary_key
        ):
            continue
        pending_properties = pending.get("properties")
        if not isinstance(pending_properties, dict):
            continue
        pending_email = pending_properties.get("email")
        if isinstance(pending_email, str) and pending_email.strip().lower() == normalized:
            candidates.append(
                _weak_email_candidate(target_type, str(pending["rid"]), right_rid, pending_properties, properties)
            )
    return candidates


def _weak_email_candidate(
    target_type: str,
    left_rid: str,
    right_rid: str,
    left_properties: dict[str, Any],
    right_properties: dict[str, Any],
) -> dict[str, Any]:
    features, evidence = _probabilistic_identity_features(left_properties, right_properties)
    confidence = round(sum(features.values()), 4)
    return {
        "object_type": target_type,
        "left_rid": left_rid,
        "right_rid": right_rid,
        "match_kind": "weak",
        "relation": "possibly_same_as",
        "confidence": min(confidence, 0.99),
        "reason": {"field": "email", "strategy": "same_normalized_email"},
        "features": features,
        "evidence": evidence,
        "score_band": _score_band(confidence),
        "match_version": "weak-email-v1",
    }


def _probabilistic_identity_features(
    left_properties: dict[str, Any],
    right_properties: dict[str, Any],
) -> tuple[dict[str, float], dict[str, Any]]:
    features = {"email_exact": 0.65}
    department_match = _same_string_value(left_properties, right_properties, "department")
    status_match = _same_string_value(left_properties, right_properties, "status")
    if department_match:
        features["department_exact"] = 0.15
    if status_match:
        features["status_exact"] = 0.05
    return features, {
        "probabilistic": {
            "email": {"strategy": "same_normalized_email", "weight": 0.65},
            "department": {"matched": department_match, "weight": 0.15},
            "status": {"matched": status_match, "weight": 0.05},
        },
        "graph_context": {"shared_links": []},
    }


def _same_string_value(left_properties: dict[str, Any], right_properties: dict[str, Any], key: str) -> bool:
    left = left_properties.get(key)
    right = right_properties.get(key)
    return isinstance(left, str) and isinstance(right, str) and left.strip().lower() == right.strip().lower()


def _score_band(confidence: float) -> str:
    if confidence >= 0.92:
        return "auto"
    if confidence >= 0.5:
        return "review"
    return "reject"


def _deterministic_rid(tenant_key: str, target_type: str, primary_key: dict[str, Any]) -> str:
    raw = json.dumps({"primary_key": primary_key, "target_type": target_type, "tenant_key": tenant_key}, sort_keys=True)
    digest = hashlib.sha256(raw.encode()).hexdigest()[:16]
    return f"ri.{target_type.lower()}.{digest}"


def _mapping_hash(mapping: dict[str, Any]) -> str:
    raw = json.dumps(mapping, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode()).hexdigest()


def _mapping_spec(mapping: dict[str, Any]) -> dict[str, Any]:
    return json.loads(json.dumps(mapping, sort_keys=True, default=str))


def _object_classification(db: Session, source_classification: str, mapping: dict[str, Any]) -> str:
    levels = [source_classification]
    properties = mapping.get("properties", {})
    property_types: dict[str, str] = {}
    target_type = mapping.get("target_type")
    if isinstance(target_type, str):
        rows = (
            db.execute(select(PropertyTypeModel).where(PropertyTypeModel.object_type_key == target_type))
            .scalars()
            .all()
        )
        property_types = {row.key: row.classification for row in rows}
    if isinstance(properties, dict):
        for property_key, spec in properties.items():
            if isinstance(spec, dict) and isinstance(spec.get("classification"), str):
                levels.append(spec["classification"])
            else:
                levels.append(property_types.get(str(property_key), "internal"))
    return high_water_mark(levels)
