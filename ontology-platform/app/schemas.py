"""Pydantic request/response contracts (the wire types of the public API)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


# ------------------------------------------------------------------ identity
class Actor(BaseModel):
    """Resolved caller. In production this comes from the auth layer / token."""

    id: str
    roles: list[str] = []
    clearance: str = "internal"  # public < internal < confidential < secret
    compartments: list[str] = []  # mandatory marking compartments held by the subject


# ------------------------------------------------------------------ objects
class ObjectOut(BaseModel):
    rid: str
    type: str
    primary_key: dict[str, Any] = {}
    properties: dict[str, Any] = {}
    links: dict[str, list[str]] = {}
    security: dict[str, Any] = {}
    provenance: dict[str, Any] = {}


# ------------------------------------------------------------------ ObjectSet
class ObjectSetOp(BaseModel):
    """One algebra step. The pipeline is evaluated left-to-right."""

    op: Literal["filter", "search", "searchAround", "pivotTo"]
    # filter: {"property": "...", "operator": "eq|neq|gt|lt|contains", "value": ...}
    # search: {"query": "..."}
    # searchAround / pivotTo: {"linkType": "..."}
    args: dict[str, Any] = {}


class ObjectSetQuery(BaseModel):
    base_type: str = Field(..., description="Starting ObjectType key")
    pipeline: list[ObjectSetOp] = []
    limit: int = 100


class ObjectSetResult(BaseModel):
    objects: list[ObjectOut]
    total: int
    redactions: int = Field(0, description="properties hidden by policy on returned objects")


# ------------------------------------------------------------------ actions
class ActionInvoke(BaseModel):
    input: dict[str, Any] = {}
    purpose: str | None = None
    dry_run: bool = False
    approve: bool = Field(False, description="explicit approval for approval-gated actions")


class ActionResult(BaseModel):
    status: Literal["applied", "simulated", "denied", "pending_approval"]
    edits: list[dict[str, Any]] = []
    simulation: dict[str, Any] = {}
    reason: str | None = None
    audit_id: int | None = None
