"""Edit — the atomic, typed unit of change (V3 ch.3.2).

Everything that mutates a fact (user edit, action, writeback) is expressed as a
list of Edits. The Edit Engine validates, simulates, applies and audits them.
"""

from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import BaseModel

EditOp = Literal["create", "modify", "link", "unlink", "delete"]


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


# ---- convenience constructors ------------------------------------------------
def create(type: str, primary_key: dict, properties: dict, security: dict | None = None) -> Edit:
    return Edit(
        op="create",
        type=type,
        rid=f"ri.{type.lower()}.{uuid.uuid4().hex[:10]}",
        primary_key=primary_key,
        properties=properties,
        security=security or {"classification": "internal"},
    )


def modify(target_rid: str, property: str, value: Any) -> Edit:
    return Edit(op="modify", target_rid=target_rid, property=property, value=value)


def link(from_rid: str, link_type: str, to_rid: str) -> Edit:
    return Edit(op="link", from_rid=from_rid, link_type=link_type, to_rid=to_rid)


def unlink(from_rid: str, link_type: str, to_rid: str) -> Edit:
    return Edit(op="unlink", from_rid=from_rid, link_type=link_type, to_rid=to_rid)
