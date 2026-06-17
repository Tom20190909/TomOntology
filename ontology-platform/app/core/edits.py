"""Edit — the atomic, typed unit of change (V3 ch.3.2).

Everything that mutates a fact (user edit, action, writeback) is expressed as a
list of Edits. The Edit Engine validates, simulates, applies and audits them.
"""

from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import BaseModel

EditOp = Literal[
    "create",
    "modify",
    "link",
    "unlink",
    "delete",
    "register_source",
    "record_mapping_spec",
    "land_raw_batch",
    "record_quality_decisions",
    "record_er_candidates",
    "resolve_er_candidate",
]


class Edit(BaseModel):
    op: EditOp
    # create
    type: str | None = None
    rid: str | None = None
    primary_key: dict[str, Any] = {}
    properties: dict[str, Any] = {}
    security: dict[str, Any] = {}
    provenance: dict[str, Any] = {}
    # modify
    target_rid: str | None = None
    property: str | None = None
    value: Any = None
    # link / unlink
    from_rid: str | None = None
    link_type: str | None = None
    to_rid: str | None = None
    # source registry
    source_key: str | None = None
    source_kind: str | None = None
    display_name: str | None = None
    config: dict[str, Any] = {}
    classification: str | None = None
    # mapping registry
    mapping_id: str | None = None
    mapping_hash: str | None = None
    mapping_source: str | None = None
    mapping_target_type: str | None = None
    mapping_spec: dict[str, Any] = {}
    # raw landing
    batch_key: str | None = None
    source_version: int | None = None
    rows: list[dict[str, Any]] = []
    status: str | None = None
    # raw quality
    rule_version: str | None = None
    quality_decisions: list[dict[str, Any]] = []
    # entity resolution
    er_candidates: list[dict[str, Any]] = []
    candidate_id: int | None = None
    candidate: dict[str, Any] = {}
    resolution: str | None = None


# ---- convenience constructors ------------------------------------------------
def create(
    type: str,
    primary_key: dict,
    properties: dict,
    security: dict | None = None,
    provenance: dict | None = None,
    rid: str | None = None,
) -> Edit:
    return Edit(
        op="create",
        type=type,
        rid=rid or f"ri.{type.lower()}.{uuid.uuid4().hex[:10]}",
        primary_key=primary_key,
        properties=properties,
        security=security or {"classification": "internal"},
        provenance=provenance or {},
    )


def modify(target_rid: str, property: str, value: Any) -> Edit:
    return Edit(op="modify", target_rid=target_rid, property=property, value=value)


def link(from_rid: str, link_type: str, to_rid: str) -> Edit:
    return Edit(op="link", from_rid=from_rid, link_type=link_type, to_rid=to_rid)


def unlink(from_rid: str, link_type: str, to_rid: str) -> Edit:
    return Edit(op="unlink", from_rid=from_rid, link_type=link_type, to_rid=to_rid)


def delete(target_rid: str) -> Edit:
    return Edit(op="delete", target_rid=target_rid)


def register_source(
    key: str,
    kind: str,
    display_name: str,
    config: dict[str, Any],
    classification: str,
) -> Edit:
    return Edit(
        op="register_source",
        source_key=key,
        source_kind=kind,
        display_name=display_name,
        config=config,
        classification=classification,
    )


def record_mapping_spec(
    mapping_id: str,
    mapping_hash: str,
    source_key: str,
    target_type: str,
    spec: dict[str, Any],
) -> Edit:
    return Edit(
        op="record_mapping_spec",
        mapping_id=mapping_id,
        mapping_hash=mapping_hash,
        mapping_source=source_key,
        mapping_target_type=target_type,
        mapping_spec=spec,
    )


def land_raw_batch(
    source_key: str,
    batch_key: str,
    source_version: int,
    rows: list[dict[str, Any]],
    provenance: dict[str, Any],
    status: str,
) -> Edit:
    return Edit(
        op="land_raw_batch",
        source_key=source_key,
        batch_key=batch_key,
        source_version=source_version,
        rows=rows,
        provenance=provenance,
        status=status,
    )


def record_quality_decisions(
    source_key: str,
    batch_key: str,
    rule_version: str,
    decisions: list[dict[str, Any]],
) -> Edit:
    return Edit(
        op="record_quality_decisions",
        source_key=source_key,
        batch_key=batch_key,
        rule_version=rule_version,
        quality_decisions=decisions,
    )


def record_er_candidates(candidates: list[dict[str, Any]]) -> Edit:
    return Edit(op="record_er_candidates", er_candidates=candidates)


def resolve_er_candidate(candidate_id: int, resolution: str, candidate: dict[str, Any]) -> Edit:
    return Edit(op="resolve_er_candidate", candidate_id=candidate_id, resolution=resolution, candidate=candidate)
