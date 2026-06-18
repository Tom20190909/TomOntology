"""Pydantic request/response contracts (the wire types of the public API)."""

from __future__ import annotations

import datetime as dt
import math
import re
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_SENSITIVE_KEY_MARKERS = (
    "auth",
    "password",
    "passwd",
    "token",
    "secret",
    "apikey",
    "privatekey",
    "authorization",
    "credential",
)
_APPROVED_SECRET_REF_SCHEMES = {"vault", "aws-secretsmanager", "azure-keyvault", "gcp-secret-manager"}
_SENSITIVE_VALUE_PATTERNS = (
    re.compile(r"\b(Bearer|Basic)\s+\S+", re.IGNORECASE),
    re.compile(r"(password|passwd|token|secret|api[_-]?key)\s*[:=]\s*[^&\s]+", re.IGNORECASE),
)


def _normalized_key(key: str) -> str:
    return re.sub(r"[^a-z0-9]", "", key.lower())


def _is_secret_ref_key(key: str) -> bool:
    lowered = key.lower().replace("-", "_")
    return lowered.endswith("_ref") or _normalized_key(key).endswith("ref")


def _is_sensitive_key(key: str) -> bool:
    normalized = _normalized_key(key)
    return any(marker in normalized for marker in _SENSITIVE_KEY_MARKERS)


def _is_valid_secret_ref(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    return urlsplit(value).scheme in _APPROVED_SECRET_REF_SCHEMES


def _string_contains_secret(value: str) -> bool:
    if "-----BEGIN " in value:
        return True
    if any(pattern.search(value) for pattern in _SENSITIVE_VALUE_PATTERNS):
        return True
    parsed = urlsplit(value)
    return bool(parsed.scheme and (parsed.username or parsed.password))


def _has_inline_secret(value: Any) -> bool:
    if isinstance(value, dict):
        for key, nested in value.items():
            sensitive_key = _is_sensitive_key(key)
            if _is_secret_ref_key(key):
                if sensitive_key and not _is_valid_secret_ref(nested):
                    return True
            elif sensitive_key:
                return True
            if _has_inline_secret(nested):
                return True
    elif isinstance(value, list):
        return any(_has_inline_secret(item) for item in value)
    elif isinstance(value, str):
        return _string_contains_secret(value)
    return False


# ------------------------------------------------------------------ identity
class Actor(BaseModel):
    """Resolved caller. In production this comes from the auth layer / token."""

    id: str
    tenant_id: str = "default"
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


class PropertyProvenanceOut(BaseModel):
    rid: str
    property: str
    kind: Literal["materialized", "derived"] = "materialized"
    mapping: dict[str, Any] | None = None
    property_mapping: dict[str, Any] | None = None
    source: dict[str, Any] | None = None
    raw_batch: dict[str, Any] | None = None
    raw_row: dict[str, Any] | None = None
    quality_decision: dict[str, Any] | None = None
    materialized_at: dt.datetime | None = None
    derived: dict[str, Any] | None = None


# ------------------------------------------------------------------ sources
class SourceCreate(BaseModel):
    key: str = Field(..., max_length=128, pattern=r"^[A-Za-z0-9_.:-]+$")
    kind: Literal["csv", "jdbc", "rest"]
    display_name: str = Field(..., max_length=256)
    config: dict[str, Any] = Field(default_factory=dict)
    classification: Literal["public", "internal", "confidential", "secret"] = "internal"

    @field_validator("config")
    @classmethod
    def reject_inline_secrets(cls, value: dict[str, Any]) -> dict[str, Any]:
        if _has_inline_secret(value):
            raise ValueError("source config must reference secrets by *_ref fields; inline secrets are not allowed")
        return value

    @model_validator(mode="after")
    def validate_source_contract(self) -> SourceCreate:
        if self.kind == "jdbc":
            from app.ingest.jdbc_connector import build_jdbc_pull_contract

            self.config = build_jdbc_pull_contract(self.config).model_dump()
        return self


class SourceOut(BaseModel):
    key: str
    kind: Literal["csv", "jdbc", "rest"]
    display_name: str
    config: dict[str, Any]
    classification: str
    created_by: str
    created_at: dt.datetime


# ------------------------------------------------------------------ ontology branches
class OntologyBranchCreate(BaseModel):
    branch: str = Field(..., max_length=128, pattern=r"^[A-Za-z0-9_.:-]+$")
    base_branch: str = Field(default="main", max_length=128, pattern=r"^[A-Za-z0-9_.:-]+$")


class OntologySchemaChangeCreate(BaseModel):
    change_type: Literal["add_property", "remove_property", "change_property_classification"]
    target_type: str = Field(..., max_length=128)
    property_key: str = Field(..., max_length=128, pattern=r"^[A-Za-z0-9_.:-]+$")
    payload: dict[str, Any] = Field(default_factory=dict)


class DeploymentSiteCreate(BaseModel):
    site_key: str = Field(..., max_length=128, pattern=r"^[A-Za-z0-9_.:-]+$")
    display_name: str = Field(..., max_length=256)
    region: str = Field(..., max_length=128)
    role: Literal["primary", "secondary", "edge", "audit"]
    status: Literal["planned", "healthy", "degraded", "unreachable", "draining"]
    rpo_seconds: int = Field(..., ge=0)
    rto_seconds: int = Field(..., ge=0)
    replication_lag_seconds: float = Field(..., ge=0)
    last_restore_duration_seconds: float | None = Field(default=None, ge=0)
    evidence: dict[str, Any] = Field(default_factory=dict)


class DeploymentHealthEvidenceCreate(BaseModel):
    status: Literal["planned", "healthy", "degraded", "unreachable", "draining"]
    replication_lag_seconds: float = Field(..., ge=0)
    last_restore_duration_seconds: float | None = Field(default=None, ge=0)
    evidence: dict[str, Any] = Field(default_factory=dict)


class DeploymentRecoveryPlanCreate(BaseModel):
    plan_key: str = Field(..., max_length=128, pattern=r"^[A-Za-z0-9_.:-]+$")
    display_name: str = Field(..., max_length=256)
    primary_site_key: str = Field(..., max_length=128, pattern=r"^[A-Za-z0-9_.:-]+$")
    recovery_site_key: str = Field(..., max_length=128, pattern=r"^[A-Za-z0-9_.:-]+$")
    rpo_seconds: int = Field(..., ge=0)
    rto_seconds: int = Field(..., ge=0)
    runbook: dict[str, Any] = Field(default_factory=dict)


class DeploymentRecoveryRunCreate(BaseModel):
    status: Literal["passed", "failed", "partial"]
    backup_lag_seconds: float = Field(..., ge=0)
    restore_duration_seconds: float = Field(..., ge=0)
    evidence: dict[str, Any] = Field(default_factory=dict)


class ComplianceEvidenceBundleCreate(BaseModel):
    bundle_key: str = Field(..., max_length=128, pattern=r"^[A-Za-z0-9_.:-]+$")
    scope: Literal["platform_resilience"]


class AgentAutonomyEvalGateCreate(BaseModel):
    autonomy_tier: Literal["T2", "T3"]
    scope: str = Field(..., max_length=256, pattern=r"^(action|read):[A-Za-z0-9_.:*:-]+$")
    thresholds: dict[str, float] = Field(..., min_length=1)
    metrics: dict[str, float] = Field(..., min_length=1)
    evidence: dict[str, Any] = Field(default_factory=dict)
    expires_at: dt.datetime

    @field_validator("expires_at")
    @classmethod
    def _expires_in_future(cls, value: dt.datetime) -> dt.datetime:
        value_utc = value.replace(tzinfo=dt.UTC) if value.tzinfo is None else value.astimezone(dt.UTC)
        if value_utc <= dt.datetime.now(dt.UTC):
            raise ValueError("expires_at must be in the future")
        return value_utc

    @field_validator("thresholds", "metrics")
    @classmethod
    def _scores_are_finite_unit_interval(cls, value: dict[str, float]) -> dict[str, float]:
        for key, score in value.items():
            if not math.isfinite(score) or score < 0 or score > 1:
                raise ValueError(f"{key} must be a finite score between 0 and 1")
        return value


class AgentAutonomyEvalGateOut(BaseModel):
    id: int
    tenant_key: str
    autonomy_tier: Literal["T2", "T3"]
    scope: str
    status: Literal["passed", "failed", "revoked"]
    thresholds: dict[str, float]
    metrics: dict[str, float]
    evidence_hash: str
    recorded_by: str
    audit_id: int
    created_at: dt.datetime
    expires_at: dt.datetime


# ------------------------------------------------------------------ raw landing
class RawBatchCreate(BaseModel):
    batch_key: str = Field(..., max_length=128, pattern=r"^[A-Za-z0-9_.:-]+$")
    source_version: int = Field(default=1, ge=1)
    rows: list[dict[str, Any]] = Field(..., min_length=1)
    provenance: dict[str, Any] = Field(default_factory=dict)
    status: Literal["landed", "quarantined", "rejected"] = "landed"


class RawBatchOut(BaseModel):
    key: str
    source_key: str
    source_version: int
    status: str
    row_count: int
    provenance: dict[str, Any]
    created_by: str
    created_at: dt.datetime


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
    plan: dict[str, Any] = Field(default_factory=dict, description="policy-safe evaluation plan evidence")


class WorkbenchObjectSetCreate(BaseModel):
    key: str = Field(..., max_length=128, pattern=r"^[A-Za-z0-9_.:-]+$")
    display_name: str = Field(..., max_length=256)
    base_type: str = Field(..., max_length=128)
    pipeline: list[ObjectSetOp] = []


class WorkbenchObjectSetShare(BaseModel):
    shared_with: list[str] = []


class WorkbenchBatchActionPreview(BaseModel):
    purpose: str | None = "workbench_batch_action"
    input_overrides: dict[str, Any] = {}
    limit: int = Field(100, ge=1, le=100)


class WorkbenchActionConsolePreview(BaseModel):
    purpose: str | None = "workbench_action_console"
    input_overrides: dict[str, Any] = {}


class WorkbenchActionConsoleCopilot(BaseModel):
    task: str = Field(..., min_length=1, max_length=1024)
    autonomy_tier: Literal["T0", "T1"] = "T0"
    action_key: str | None = None
    input_overrides: dict[str, Any] = {}
    purpose: str | None = "workbench_action_console_copilot"
    limit: int = Field(default=5, ge=1, le=20)


class WorkbenchCommentCreate(BaseModel):
    body: str = Field(..., min_length=1, max_length=4000)


class WorkbenchObjectSetOut(BaseModel):
    key: str
    display_name: str
    owner: str
    base_type: str
    pipeline: list[ObjectSetOp]
    shared_with: list[str]
    created_at: dt.datetime
    updated_at: dt.datetime
    result: ObjectSetResult


class WorkbenchObjectSetListOut(BaseModel):
    objectsets: list[WorkbenchObjectSetOut]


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
    approval_id: int | None = None
    needs_approval: bool = False


# ------------------------------------------------------------------ AI tools
class AgentToolOut(BaseModel):
    key: str
    binding_type: Literal["action", "function"]
    bound_to: str
    display_name: str
    description_for_llm: str
    input_schema: dict[str, Any] = {}
    autonomy_tier: Literal["T0", "T1", "T2", "T3"]
    risk_tier: Literal["low", "medium", "high", "critical"]


class AgentToolListOut(BaseModel):
    tools: list[AgentToolOut] = []


class OntologyRagSearch(BaseModel):
    query: str = Field(..., min_length=1, max_length=512)
    base_type: str | None = None
    pipeline: list[ObjectSetOp] = []
    limit: int = Field(default=5, ge=1, le=50)


class OntologyRagContextOut(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    rid: str
    type: str
    score: float
    text: str
    schema_: dict[str, Any] = Field(alias="schema")
    source: dict[str, Any]
    security: dict[str, Any]
    object: ObjectOut


class OntologyRagSearchOut(BaseModel):
    contexts: list[OntologyRagContextOut] = []


class AgentInvokeRequest(BaseModel):
    task: str = Field(..., min_length=1, max_length=1024)
    autonomy_tier: Literal["T0", "T1", "T2", "T3"] = "T0"
    base_type: str | None = None
    pipeline: list[ObjectSetOp] = []
    limit: int = Field(default=5, ge=1, le=20)
    action_key: str | None = None
    action_input: dict[str, Any] = {}
    purpose: str | None = None


class AgentInvokeOut(BaseModel):
    status: Literal["completed", "drafted", "denied", "applied"]
    autonomy_tier: Literal["T0", "T1", "T2", "T3"]
    message: str
    contexts: list[OntologyRagContextOut] = []
    action: dict[str, Any] | None = None
    audit_id: int | None = None
    approval_id: int | None = None
