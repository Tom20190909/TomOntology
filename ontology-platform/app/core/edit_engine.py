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
from app.entity_resolution.evidence import sanitize_candidate_evidence
from app.models import (
    EditLogModel,
    EntityResolutionCandidateModel,
    LinkModel,
    LinkTypeModel,
    MappingSpecModel,
    ObjectModel,
    OutboxModel,
    RawBatchModel,
    RawQualityDecisionModel,
    RawRowModel,
    SourceRegistryModel,
)


def audit_payload(edit: Edit) -> dict:
    if edit.op == "land_raw_batch":
        payload = edit.model_dump(exclude_none=True, exclude={"rows"})
        payload["row_count"] = len(edit.rows)
        return payload
    if edit.op == "record_quality_decisions":
        payload = edit.model_dump(exclude_none=True, exclude={"quality_decisions"})
        payload["decision_count"] = len(edit.quality_decisions)
        return payload
    if edit.op == "record_er_candidates":
        payload = edit.model_dump(exclude_none=True, exclude={"er_candidates"})
        payload["candidate_count"] = len(edit.er_candidates)
        return payload
    return edit.model_dump(exclude_none=True)


def _compensation_payload(edit: Edit) -> dict:
    return edit.model_dump(exclude_none=True, exclude_defaults=True)


def _inverse_edit(db: Session, edit: Edit) -> Edit | None:
    if edit.op == "create" and edit.rid:
        return Edit(op="delete", target_rid=edit.rid)
    if edit.op == "modify" and edit.target_rid and edit.property:
        obj = db.get(ObjectModel, edit.target_rid)
        if obj is None or edit.property not in obj.properties:
            return None
        return Edit(
            op="modify",
            target_rid=edit.target_rid,
            property=edit.property,
            value=obj.properties[edit.property],
        )
    if edit.op == "link" and edit.from_rid and edit.link_type and edit.to_rid:
        return Edit(op="unlink", from_rid=edit.from_rid, link_type=edit.link_type, to_rid=edit.to_rid)
    if edit.op == "unlink" and edit.from_rid and edit.link_type and edit.to_rid:
        existing = (
            db.execute(
                select(LinkModel.id)
                .where(
                    LinkModel.from_rid == edit.from_rid,
                    LinkModel.link_type == edit.link_type,
                    LinkModel.to_rid == edit.to_rid,
                )
                .limit(1)
            ).first()
            is not None
        )
        if not existing:
            return None
        return Edit(op="link", from_rid=edit.from_rid, link_type=edit.link_type, to_rid=edit.to_rid)
    if edit.op == "delete" and edit.target_rid:
        obj = db.get(ObjectModel, edit.target_rid)
        if obj is None or obj.deleted:
            return None
        return Edit(
            op="create",
            type=obj.type,
            rid=obj.rid,
            primary_key=obj.primary_key,
            properties=obj.properties,
            security=obj.security,
            provenance=obj.provenance,
        )
    return None


def compensation_plan(db: Session, edits: list[Edit]) -> dict:
    inverse_payloads: list[dict] = []
    unsupported_ops: list[str] = []
    for edit in reversed(edits):
        inverse = _inverse_edit(db, edit)
        if inverse is None:
            unsupported_ops.append(edit.op)
            continue
        inverse_payloads.append(_compensation_payload(inverse))
    return {
        "available": not unsupported_ops,
        "edits": inverse_payloads,
        "unsupported_ops": unsupported_ops,
    }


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
        elif e.op == "record_mapping_spec":
            changes.append({"op": "record_mapping_spec", "mapping_id": e.mapping_id, "hash": e.mapping_hash})
        elif e.op == "land_raw_batch":
            changes.append({"op": "land_raw_batch", "key": e.batch_key, "source": e.source_key, "rows": len(e.rows)})
        elif e.op == "record_quality_decisions":
            changes.append(
                {
                    "op": "record_quality_decisions",
                    "key": e.batch_key,
                    "source": e.source_key,
                    "rule_version": e.rule_version,
                    "decisions": len(e.quality_decisions),
                }
            )
        elif e.op == "record_er_candidates":
            changes.append({"op": "record_er_candidates", "candidates": len(e.er_candidates)})
        elif e.op == "resolve_er_candidate":
            changes.append({"op": "resolve_er_candidate", "candidate_id": e.candidate_id, "resolution": e.resolution})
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


def _validate_link_edit(db: Session, edit: Edit) -> None:
    if not edit.from_rid or not edit.link_type or not edit.to_rid:
        raise ValueError("link edit is missing edge identity")
    link_type = db.get(LinkTypeModel, edit.link_type)
    if link_type is None:
        raise ValueError(f"link type not found: {edit.link_type}")

    db.flush()
    from_obj = db.get(ObjectModel, edit.from_rid)
    to_obj = db.get(ObjectModel, edit.to_rid)
    if from_obj is None or to_obj is None or from_obj.deleted or to_obj.deleted:
        raise ValueError("link endpoint object not found")
    if from_obj.tenant_key != to_obj.tenant_key:
        raise ValueError("link endpoints cross tenant boundary")
    if from_obj.type != link_type.from_type or to_obj.type != link_type.to_type:
        raise ValueError("link endpoint types do not match link type")


def apply(
    db: Session,
    edits: list[Edit],
    *,
    actor: str,
    tenant_key: str = "default",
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
            payload_override: dict | None = None
            if e.op == "create":
                db.add(
                    ObjectModel(
                        rid=e.rid,
                        tenant_key=tenant_key,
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
                _validate_link_edit(db, e)
                db.add(LinkModel(from_rid=e.from_rid, link_type=e.link_type, to_rid=e.to_rid))
            elif e.op == "unlink":
                _validate_link_edit(db, e)
                db.query(LinkModel).filter_by(from_rid=e.from_rid, link_type=e.link_type, to_rid=e.to_rid).delete()
            elif e.op == "delete":
                obj = db.get(ObjectModel, e.target_rid)
                if obj is None or obj.deleted:
                    raise ValueError(f"delete target not found: {e.target_rid}")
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
            elif e.op == "record_mapping_spec":
                mapping_id = e.mapping_id
                mapping_hash = e.mapping_hash
                mapping_source = e.mapping_source
                mapping_target_type = e.mapping_target_type
                if not all(
                    isinstance(value, str) and value
                    for value in (mapping_id, mapping_hash, mapping_source, mapping_target_type)
                ):
                    raise ValueError("record_mapping_spec edit is missing mapping identity")
                assert isinstance(mapping_id, str)
                assert isinstance(mapping_hash, str)
                assert isinstance(mapping_source, str)
                assert isinstance(mapping_target_type, str)
                if len(mapping_hash) != 64:
                    raise ValueError("mapping hash must be a sha256 hex digest")
                if not isinstance(e.mapping_spec, dict) or not e.mapping_spec:
                    raise ValueError("record_mapping_spec edit requires a mapping spec")
                if db.get(SourceRegistryModel, mapping_source) is None:
                    raise ValueError(f"source not found: {mapping_source}")
                existing_spec = db.get(MappingSpecModel, mapping_hash)
                if existing_spec is not None:
                    if existing_spec.spec != e.mapping_spec:
                        raise ValueError(f"mapping spec hash conflict: {mapping_hash}")
                    continue
                db.add(
                    MappingSpecModel(
                        mapping_hash=mapping_hash,
                        mapping_id=mapping_id,
                        source_key=mapping_source,
                        target_type=mapping_target_type,
                        spec=e.mapping_spec,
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
            elif e.op == "record_quality_decisions":
                if e.source_key is None or e.batch_key is None or e.rule_version is None:
                    raise ValueError("record_quality_decisions edit is missing source, batch, or rule version")
                batch = db.get(RawBatchModel, e.batch_key)
                if batch is None:
                    raise ValueError(f"raw batch not found: {e.batch_key}")
                if batch.source_key != e.source_key:
                    raise ValueError(f"raw batch source mismatch: {e.batch_key}")
                existing = db.execute(
                    select(RawQualityDecisionModel.id)
                    .where(
                        RawQualityDecisionModel.batch_key == e.batch_key,
                        RawQualityDecisionModel.rule_version == e.rule_version,
                    )
                    .limit(1)
                ).first()
                if existing is not None:
                    raise ValueError(f"quality decisions already exist for {e.batch_key} at {e.rule_version}")
                for decision in e.quality_decisions:
                    row_id = decision.get("row_id")
                    row_ordinal = decision.get("row_ordinal")
                    status = decision.get("status")
                    failed_rules = decision.get("failed_rules")
                    if not isinstance(row_id, int) or not isinstance(row_ordinal, int):
                        raise ValueError("quality decision is missing row identity")
                    if status not in {"clean", "quarantined", "rejected"}:
                        raise ValueError("quality decision status is invalid")
                    if not isinstance(failed_rules, list):
                        raise ValueError("quality decision failed_rules must be a list")
                    raw_row = db.get(RawRowModel, row_id)
                    if (
                        raw_row is None
                        or raw_row.batch_key != e.batch_key
                        or raw_row.source_key != e.source_key
                        or raw_row.ordinal != row_ordinal
                    ):
                        raise ValueError("quality decision row identity does not match the target batch")
                    db.add(
                        RawQualityDecisionModel(
                            batch_key=e.batch_key,
                            source_key=e.source_key,
                            row_id=row_id,
                            row_ordinal=row_ordinal,
                            rule_version=e.rule_version,
                            status=status,
                            failed_rules=failed_rules,
                            decided_by=actor,
                        )
                    )
            elif e.op == "record_er_candidates":
                db.flush()
                inserted_count = 0
                for candidate in e.er_candidates:
                    object_type = candidate.get("object_type")
                    left_rid = candidate.get("left_rid")
                    right_rid = candidate.get("right_rid")
                    match_kind = candidate.get("match_kind")
                    relation = candidate.get("relation", "possibly_same_as")
                    confidence = candidate.get("confidence")
                    reason = candidate.get("reason")
                    features = candidate.get("features", {})
                    evidence = candidate.get("evidence", {})
                    score_band = candidate.get("score_band", "review")
                    match_version = candidate.get("match_version")
                    if not all(isinstance(value, str) and value for value in (object_type, left_rid, right_rid)):
                        raise ValueError("entity resolution candidate is missing object identity")
                    if match_kind != "weak":
                        raise ValueError("entity resolution candidate match_kind is invalid")
                    if relation not in {"same_as", "possibly_same_as", "conflicts_with", "supersedes"}:
                        raise ValueError("entity resolution candidate relation is invalid")
                    if not isinstance(confidence, int | float) or confidence <= 0 or confidence >= 1:
                        raise ValueError("entity resolution candidate confidence must be between 0 and 1")
                    if not isinstance(reason, dict):
                        raise ValueError("entity resolution candidate reason must be an object")
                    if not isinstance(features, dict):
                        raise ValueError("entity resolution candidate features must be an object")
                    if not isinstance(evidence, dict):
                        raise ValueError("entity resolution candidate evidence must be an object")
                    if score_band not in {"auto", "review", "reject"}:
                        raise ValueError("entity resolution candidate score_band is invalid")
                    if not isinstance(match_version, str) or not match_version:
                        raise ValueError("entity resolution candidate match_version is required")
                    left = db.get(ObjectModel, left_rid)
                    right = db.get(ObjectModel, right_rid)
                    if left is None or right is None or left.deleted or right.deleted:
                        raise ValueError("entity resolution candidate objects must exist")
                    if left.type != object_type or right.type != object_type or left.rid == right.rid:
                        raise ValueError("entity resolution candidate object types do not match")
                    existing = db.execute(
                        select(EntityResolutionCandidateModel.id)
                        .where(
                            EntityResolutionCandidateModel.left_rid == left_rid,
                            EntityResolutionCandidateModel.right_rid == right_rid,
                            EntityResolutionCandidateModel.match_version == match_version,
                        )
                        .limit(1)
                    ).first()
                    if existing is not None:
                        continue
                    db.add(
                        EntityResolutionCandidateModel(
                            object_type=object_type,
                            left_rid=left_rid,
                            right_rid=right_rid,
                            match_kind=match_kind,
                            relation=str(relation),
                            status="pending",
                            confidence=float(confidence),
                            reason=reason,
                            features=features,
                            evidence=sanitize_candidate_evidence(evidence),
                            score_band=str(score_band),
                            match_version=match_version,
                            created_by=actor,
                        )
                    )
                    inserted_count += 1
                if inserted_count == 0:
                    continue
                payload_override = audit_payload(e)
                payload_override["candidate_count"] = inserted_count
            elif e.op == "resolve_er_candidate":
                if e.candidate_id is None or e.resolution != "accepted":
                    raise ValueError("entity resolution candidate resolution is invalid")
                resolved_candidate = db.get(EntityResolutionCandidateModel, e.candidate_id)
                if resolved_candidate is None or resolved_candidate.status != "pending":
                    raise ValueError("pending entity resolution candidate not found")
                resolved_candidate.status = "accepted"

            payload = payload_override or audit_payload(e)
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
