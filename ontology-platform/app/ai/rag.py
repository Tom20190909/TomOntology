from __future__ import annotations

import datetime as dt
import hashlib
import math
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import objectset, policy
from app.core.audit import write_audit
from app.core.objectset import _materialize, _property_classifications, _visible_derived_security, _visible_links_of
from app.core.provenance import public_object_provenance
from app.models import AuditLogModel, ObjectModel, OntologyVectorProjectionModel, PropertyTypeModel
from app.schemas import Actor, ObjectOut, ObjectSetOp

EMBEDDING_DIMS = 16


def _tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def embedding_for_text(text: str) -> list[float]:
    buckets = [0.0] * EMBEDDING_DIMS
    for token in _tokens(text):
        digest = hashlib.sha256(token.encode("utf-8")).digest()
        buckets[digest[0] % EMBEDDING_DIMS] += 1.0
    norm = math.sqrt(sum(value * value for value in buckets))
    if norm == 0:
        return buckets
    return [value / norm for value in buckets]


def _cosine(left: list[float], right: list[float]) -> float:
    return sum(a * b for a, b in zip(left, right, strict=False))


def _property_rows(db: Session, object_type: str) -> list[PropertyTypeModel]:
    return list(
        db.execute(select(PropertyTypeModel).where(PropertyTypeModel.object_type_key == object_type)).scalars().all()
    )


def _projection_content(obj: ObjectModel, rows: list[PropertyTypeModel]) -> dict[str, str]:
    known_properties = {
        row.key
        for row in rows
        if row.write_mode != "derived"
        and policy.CLASSIFICATION_RANK.get(row.classification, 1) <= policy.CLASSIFICATION_RANK["internal"]
    }
    return {key: str(value) for key, value in (obj.properties or {}).items() if key in known_properties}


def _projection_schema(obj: ObjectModel, rows: list[PropertyTypeModel]) -> dict[str, Any]:
    return {
        "object_type": obj.type,
        "primary_key": obj.primary_key,
        "properties": {
            row.key: {
                "data_type": row.data_type,
                "classification": row.classification,
                "write_mode": row.write_mode,
            }
            for row in rows
        },
    }


def _text_from_content(content: dict[str, str]) -> str:
    return " ".join(f"{key}: {value}" for key, value in sorted(content.items()))


def project_object_context(db: Session, rid: str, outbox_id: int) -> None:
    obj = db.get(ObjectModel, rid)
    if obj is None:
        raise ValueError(f"ontology vector projection object not found: {rid}")
    rows = _property_rows(db, obj.type)
    content = _projection_content(obj, rows)
    text = _text_from_content(content)
    security_token_fields = policy.opensearch_document_security_tokens(obj.security or {})
    projection = db.get(OntologyVectorProjectionModel, rid)
    values = {
        "tenant_key": obj.tenant_key,
        "type": obj.type,
        "text": text,
        "embedding": embedding_for_text(text),
        "schema": _projection_schema(obj, rows),
        "content": content,
        "property_classifications": {row.key: row.classification for row in rows},
        "security_tokens": security_token_fields["security_tokens"],
        "security_token_count": security_token_fields["security_token_count"],
        "security": obj.security,
        "provenance": obj.provenance,
        "deleted": obj.deleted,
        "projected_outbox_id": outbox_id,
        "projected_at": dt.datetime.now(dt.UTC),
    }
    if projection is None:
        db.add(OntologyVectorProjectionModel(rid=obj.rid, **values))
        return
    for key, value in values.items():
        setattr(projection, key, value)


def _visible_content(projection: OntologyVectorProjectionModel, actor: Actor) -> dict[str, str]:
    classifications = projection.property_classifications or {}
    content = projection.content or {}
    visible: dict[str, str] = {}
    for key, value in content.items():
        if policy.can_read_classification(actor, str(classifications.get(key, "internal"))):
            visible[str(key)] = str(value)
    return visible


def _visible_schema(projection: OntologyVectorProjectionModel, actor: Actor) -> dict[str, Any]:
    schema = projection.schema or {}
    properties = schema.get("properties", {})
    visible_properties: dict[str, Any] = {}
    if isinstance(properties, dict):
        for key, spec in properties.items():
            if not isinstance(spec, dict):
                continue
            classification = str(spec.get("classification", "internal"))
            if policy.can_read_classification(actor, classification):
                visible_properties[str(key)] = spec
    return {
        "object_type": projection.type,
        "primary_key": schema.get("primary_key", {}),
        "properties": visible_properties,
    }


def _object_out(db: Session, obj: ObjectModel, actor: Actor) -> ObjectOut:
    mat = _materialize(db, obj)
    prop_classes = _property_classifications(db, obj.type)
    prop_classes.update(mat["security"].get("derived_classifications", {}))
    props, _ = policy.redact_properties(
        actor,
        mat["properties"],
        prop_classes,
        mat["security"].get("derived_markings", {}),
    )
    return ObjectOut(
        rid=obj.rid,
        type=obj.type,
        primary_key=obj.primary_key,
        properties=props,
        links=_visible_links_of(db, obj.rid, actor),
        security=_visible_derived_security(mat["security"], actor),
        provenance=public_object_provenance(obj.provenance, actor),
    )


def _text_from_object_out(obj: ObjectOut) -> str:
    return _text_from_content({key: str(value) for key, value in obj.properties.items()})


def _objectset_refinement_results(
    db: Session,
    actor: Actor,
    query: str,
    base_type: str | None,
    pipeline: list[ObjectSetOp],
    limit: int,
) -> dict[str, ObjectOut] | None:
    if base_type is None:
        return None
    search_pipeline = [ObjectSetOp(op="search", args={"query": query}), *pipeline]
    result = objectset.evaluate(db, base_type, search_pipeline, actor, max(limit * 20, 100))
    return {obj.rid: obj for obj in result.objects}


def search_contexts(
    db: Session,
    actor: Actor,
    query: str,
    base_type: str | None,
    pipeline: list[ObjectSetOp],
    limit: int,
) -> list[dict[str, Any]]:
    policy.install_database_policy_context(db, actor)
    visible_types = policy.tenant_visible_object_types(db, actor)
    if not visible_types:
        return []
    if base_type is not None and base_type not in visible_types:
        return []
    refined_objects = _objectset_refinement_results(db, actor, query, base_type, pipeline, limit)
    if refined_objects == {}:
        return []
    visibility_clause = policy.object_visibility_predicate(actor, base_type).to_sqlalchemy(db.get_bind().dialect.name)
    if visibility_clause is False:
        return []

    where_clauses: list[Any] = [
        OntologyVectorProjectionModel.deleted.is_(False),
        OntologyVectorProjectionModel.tenant_key == actor.tenant_id,
        ObjectModel.type.in_(visible_types),
    ]
    if visibility_clause is not True:
        where_clauses.append(visibility_clause)
    stmt = (
        select(OntologyVectorProjectionModel)
        .join(ObjectModel, OntologyVectorProjectionModel.rid == ObjectModel.rid)
        .where(*where_clauses)
    )
    if base_type is not None:
        stmt = stmt.where(OntologyVectorProjectionModel.type == base_type)
    if refined_objects is not None:
        stmt = stmt.where(OntologyVectorProjectionModel.rid.in_(set(refined_objects)))

    query_tokens = set(_tokens(query))
    query_embedding = embedding_for_text(query)
    scored: list[tuple[float, OntologyVectorProjectionModel, str]] = []
    for projection in db.execute(stmt).scalars().all():
        refined_object = refined_objects.get(projection.rid) if refined_objects is not None else None
        visible_text = (
            _text_from_object_out(refined_object)
            if refined_object is not None
            else _text_from_content(_visible_content(projection, actor))
        )
        if not visible_text or not query_tokens.intersection(_tokens(visible_text)):
            continue
        score = _cosine(query_embedding, embedding_for_text(visible_text))
        if query.lower() in visible_text.lower():
            score += 1.0
        if score > 0:
            scored.append((score, projection, visible_text))

    contexts: list[dict[str, Any]] = []
    for score, projection, visible_text in sorted(scored, key=lambda item: item[0], reverse=True)[:limit]:
        obj = db.get(ObjectModel, projection.rid)
        if obj is None:
            continue
        object_out = refined_objects.get(projection.rid) if refined_objects is not None else None
        if object_out is None:
            object_out = _object_out(db, obj, actor)
        contexts.append(
            {
                "rid": projection.rid,
                "type": projection.type,
                "score": score,
                "text": visible_text,
                "schema": _visible_schema(projection, actor),
                "source": {
                    "projected_outbox_id": projection.projected_outbox_id,
                    "projected_at": projection.projected_at.isoformat(),
                    "provenance": public_object_provenance(projection.provenance, actor),
                },
                "security": object_out.security,
                "object": object_out,
            }
        )
    return contexts


def audit_rag_search(
    db: Session,
    actor: Actor,
    *,
    query: str,
    base_type: str | None,
    pipeline: list[ObjectSetOp],
    context_rids: list[str],
) -> AuditLogModel:
    return write_audit(
        db,
        actor=f"agent:{actor.id}",
        action_key="ai.rag.search",
        purpose=None,
        decision={
            "allowed": True,
            "query_hash": hashlib.sha256(query.encode("utf-8")).hexdigest(),
            "query_length": len(query),
            "base_type": base_type,
            "pipeline": [step.model_dump() for step in pipeline],
            "context_rids": context_rids,
        },
        edits=[],
        simulation={},
        status="simulated",
        is_agent=True,
    )
