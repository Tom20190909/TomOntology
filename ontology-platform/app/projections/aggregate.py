from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, cast

from sqlalchemy import bindparam, func, select, text
from sqlalchemy.orm import Session

from app.core import policy
from app.models import ObjectSearchProjectionModel, PropertyTypeModel
from app.schemas import Actor


@dataclass(frozen=True)
class PropertyAggregate:
    buckets: dict[str, int]
    redacted: bool = False


def aggregate_property_counts(db: Session, object_type: str, property_key: str, actor: Actor) -> PropertyAggregate:
    policy.install_database_policy_context(db, actor)
    ontology_classification = _ontology_property_classification(db, object_type, property_key)
    if ontology_classification is None or not policy.can_read_classification(actor, ontology_classification):
        return PropertyAggregate(buckets={}, redacted=True)

    visibility = _projection_visibility_clauses(db, object_type, actor)
    if visibility is False:
        return PropertyAggregate(buckets={}, redacted=True)
    visibility_clauses = cast(list[Any], visibility)

    rows = (
        db.execute(
            select(ObjectSearchProjectionModel).where(*visibility_clauses).order_by(ObjectSearchProjectionModel.rid)
        )
        .scalars()
        .all()
    )
    buckets: dict[str, int] = {}
    redacted = False
    for row in rows:
        property_classification = row.property_classifications.get(property_key, ontology_classification)
        if not policy.can_read_classification(actor, str(property_classification)):
            redacted = True
            continue
        if property_key not in row.properties:
            continue
        bucket = str(row.properties[property_key])
        buckets[bucket] = buckets.get(bucket, 0) + 1
    return PropertyAggregate(buckets=buckets, redacted=redacted)


def _ontology_property_classification(db: Session, object_type: str, property_key: str) -> str | None:
    return db.execute(
        select(PropertyTypeModel.classification).where(
            PropertyTypeModel.object_type_key == object_type,
            PropertyTypeModel.key == property_key,
        )
    ).scalar_one_or_none()


def _projection_visibility_clauses(db: Session, object_type: str, actor: Actor) -> list[Any] | bool:
    if not policy.tenant_can_use_object_type(db, actor, object_type):
        return False
    predicate = policy.object_visibility_predicate(actor, object_type)
    if not predicate.allowed:
        return False

    visible_levels = [
        level for level, rank in policy.CLASSIFICATION_RANK.items() if rank <= predicate.max_classification_rank
    ]
    clauses: list[Any] = [
        ObjectSearchProjectionModel.tenant_key == actor.tenant_id,
        ObjectSearchProjectionModel.type == object_type,
        ObjectSearchProjectionModel.deleted.is_(False),
        func.coalesce(ObjectSearchProjectionModel.security["classification"].as_string(), "internal").in_(
            visible_levels
        ),
    ]
    if predicate.object_types is not None:
        clauses.append(ObjectSearchProjectionModel.type.in_(predicate.object_types))
    clauses.append(_projection_compartments_clause(db.get_bind().dialect.name, actor))
    return clauses


def _projection_compartments_clause(dialect_name: str, actor: Actor) -> Any:
    if dialect_name == "postgresql":
        return text(
            """
            COALESCE(object_search_projection.security->'compartments', '[]'::jsonb)
              <@ CAST(:aggregate_actor_compartments AS jsonb)
            """
        ).bindparams(aggregate_actor_compartments=json.dumps(sorted(actor.compartments)))

    actor_compartments = tuple(sorted(actor.compartments)) or ("__no_compartment__",)
    return text(
        """
        NOT EXISTS (
          SELECT 1
          FROM json_each(COALESCE(json_extract(object_search_projection.security, '$.compartments'), '[]'))
          WHERE value NOT IN :aggregate_actor_compartments
        )
        """
    ).bindparams(bindparam("aggregate_actor_compartments", actor_compartments, expanding=True))
