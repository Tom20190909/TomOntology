"""SQLAlchemy ORM — the System of Record.

Two layers:
  1. Ontology definition (metamodel): ObjectType / PropertyType / LinkType / ActionType
  2. Object instances + the event-sourced Edit log + immutable Audit log

For the scaffold, object properties are stored as JSON on `obj`. In production
(see the engineering spec, section "DDL") properties are additionally projected
into normalized/search/graph read models via CQRS.
"""

from __future__ import annotations

import datetime as dt
import uuid

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


def _uuid() -> str:
    return uuid.uuid4().hex


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


ID_TYPE = BigInteger().with_variant(Integer, "sqlite")


# ---------------------------------------------------------------- metamodel
class ObjectTypeModel(Base):
    __tablename__ = "object_type"
    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    package: Mapped[str | None] = mapped_column(ForeignKey("ontology_package.name"), nullable=True)
    display_name: Mapped[str] = mapped_column(String(256))
    definition: Mapped[dict] = mapped_column(JSON, default=dict)  # full JSON spec
    schema_ver: Mapped[int] = mapped_column(Integer, default=1)


class PropertyTypeModel(Base):
    __tablename__ = "property_type"
    __table_args__ = (UniqueConstraint("object_type", "key", name="uq_property_type_object_type_key"),)

    id: Mapped[int] = mapped_column(ID_TYPE, primary_key=True, autoincrement=True)
    object_type_key: Mapped[str] = mapped_column("object_type", ForeignKey("object_type.key", ondelete="CASCADE"))
    key: Mapped[str] = mapped_column(String(128))
    data_type: Mapped[str] = mapped_column(String(64))  # string|int|float|bool|datetime
    cardinality: Mapped[str] = mapped_column(String(32), default="single")
    classification: Mapped[str] = mapped_column(String(32), default="internal")
    write_mode: Mapped[str] = mapped_column(String(32), default="pipeline-backed")  # pipeline|action|derived
    derived_expr: Mapped[str | None] = mapped_column(Text, nullable=True)  # function key for derived
    source_mapping: Mapped[dict | None] = mapped_column(JSON, nullable=True)


class LinkTypeModel(Base):
    __tablename__ = "link_type"
    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    from_type: Mapped[str] = mapped_column(ForeignKey("object_type.key"))
    to_type: Mapped[str] = mapped_column(ForeignKey("object_type.key"))
    cardinality: Mapped[str] = mapped_column(String(32), default="many")
    direction: Mapped[str] = mapped_column(String(32), default="directed")
    temporal: Mapped[bool] = mapped_column(Boolean, default=False)


class ActionTypeModel(Base):
    __tablename__ = "action_type"
    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    package: Mapped[str | None] = mapped_column(ForeignKey("ontology_package.name"), nullable=True)
    display_name: Mapped[str] = mapped_column(String(256))
    target_type: Mapped[str] = mapped_column(ForeignKey("object_type.key"))
    definition: Mapped[dict] = mapped_column(JSON, default=dict)  # input schema, approval, function key


class AgentToolBindingModel(Base):
    __tablename__ = "agent_tool_binding"
    __table_args__ = (
        UniqueConstraint("binding_type", "bound_to", name="uq_agent_tool_binding_bound_to"),
        CheckConstraint("binding_type IN ('action', 'function')", name="ck_agent_tool_binding_type"),
        CheckConstraint("autonomy_tier IN ('T0', 'T1', 'T2', 'T3')", name="ck_agent_tool_binding_autonomy"),
        CheckConstraint("risk_tier IN ('low', 'medium', 'high', 'critical')", name="ck_agent_tool_binding_risk"),
        Index("ix_agent_tool_binding_enabled", "enabled"),
    )

    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    binding_type: Mapped[str] = mapped_column(String(32), nullable=False)
    bound_to: Mapped[str] = mapped_column(String(128), nullable=False)
    display_name: Mapped[str] = mapped_column(String(256), nullable=False)
    description_for_llm: Mapped[str] = mapped_column(Text, nullable=False)
    input_schema: Mapped[dict] = mapped_column(JSON, default=dict)
    autonomy_tier: Mapped[str] = mapped_column(String(8), nullable=False)
    risk_tier: Mapped[str] = mapped_column(String(32), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)


class AgentAutonomyEvalGateModel(Base):
    __tablename__ = "agent_autonomy_eval_gate"
    __table_args__ = (
        CheckConstraint("autonomy_tier IN ('T2', 'T3')", name="ck_agent_autonomy_eval_gate_tier"),
        CheckConstraint("status IN ('passed', 'failed', 'revoked')", name="ck_agent_autonomy_eval_gate_status"),
        Index(
            "ix_agent_autonomy_eval_gate_lookup",
            "tenant_key",
            "autonomy_tier",
            "scope",
            "status",
            "expires_at",
        ),
        Index("ix_agent_autonomy_eval_gate_audit_id", "audit_id"),
    )

    id: Mapped[int] = mapped_column(ID_TYPE, primary_key=True, autoincrement=True)
    tenant_key: Mapped[str] = mapped_column(ForeignKey("tenant.key"), nullable=False)
    autonomy_tier: Mapped[str] = mapped_column(String(8), nullable=False)
    scope: Mapped[str] = mapped_column(String(256), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    thresholds: Mapped[dict] = mapped_column(JSON, default=dict)
    metrics: Mapped[dict] = mapped_column(JSON, default=dict)
    evidence: Mapped[dict] = mapped_column(JSON, default=dict)
    evidence_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    recorded_by: Mapped[str] = mapped_column(String(128), nullable=False)
    audit_id: Mapped[int] = mapped_column(ForeignKey("audit_log.id"), nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)
    expires_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class AgentEvalReportModel(Base):
    __tablename__ = "agent_eval_report"
    __table_args__ = (
        CheckConstraint("status IN ('passed', 'failed')", name="ck_agent_eval_report_status"),
        Index("ix_agent_eval_report_lookup", "tenant_key", "status", "expires_at", "created_at"),
        Index("ix_agent_eval_report_hash", "tenant_key", "report_hash"),
        Index("ix_agent_eval_report_audit_id", "audit_id"),
    )

    id: Mapped[int] = mapped_column(ID_TYPE, primary_key=True, autoincrement=True)
    tenant_key: Mapped[str] = mapped_column(ForeignKey("tenant.key"), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    summary: Mapped[dict] = mapped_column(JSON, default=dict)
    cases: Mapped[list] = mapped_column(JSON, default=list)
    metrics: Mapped[dict] = mapped_column(JSON, default=dict)
    report_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    evidence_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    recorded_by: Mapped[str] = mapped_column(String(128), nullable=False)
    audit_id: Mapped[int] = mapped_column(ForeignKey("audit_log.id"), nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)
    expires_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class TenantModel(Base):
    __tablename__ = "tenant"

    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    display_name: Mapped[str] = mapped_column(String(256), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="active")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)


class OntologyPackageModel(Base):
    __tablename__ = "ontology_package"
    name: Mapped[str] = mapped_column(Text, primary_key=True)
    version: Mapped[str] = mapped_column(Text)
    owner: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, default="draft")
    branch: Mapped[str] = mapped_column(Text, default="main")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)


class TenantPackageInstallModel(Base):
    __tablename__ = "tenant_package_install"
    __table_args__ = (
        UniqueConstraint("tenant_key", "package_name", name="uq_tenant_package_install_tenant_package"),
        Index("ix_tenant_package_install_tenant", "tenant_key"),
    )

    id: Mapped[int] = mapped_column(ID_TYPE, primary_key=True, autoincrement=True)
    tenant_key: Mapped[str] = mapped_column(ForeignKey("tenant.key"), nullable=False)
    package_name: Mapped[str] = mapped_column(ForeignKey("ontology_package.name"), nullable=False)
    package_version: Mapped[str] = mapped_column(Text, nullable=False)
    installed_by: Mapped[str] = mapped_column(String(128), nullable=False)
    installed_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)


class TenantMembershipModel(Base):
    __tablename__ = "tenant_membership"
    __table_args__ = (
        Index("ix_tenant_membership_actor", "actor_id"),
        CheckConstraint("json_array_length(roles) > 0", name="ck_tenant_membership_roles_nonempty"),
    )

    tenant_key: Mapped[str] = mapped_column(ForeignKey("tenant.key"), primary_key=True)
    actor_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    roles: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)


class OntologyBranchModel(Base):
    __tablename__ = "ontology_branch"
    __table_args__ = (
        UniqueConstraint("tenant_key", "package_name", "branch", name="uq_ontology_branch_tenant_package_branch"),
        Index("ix_ontology_branch_tenant_package", "tenant_key", "package_name"),
    )

    id: Mapped[int] = mapped_column(ID_TYPE, primary_key=True, autoincrement=True)
    tenant_key: Mapped[str] = mapped_column(ForeignKey("tenant.key"), nullable=False)
    package_name: Mapped[str] = mapped_column(ForeignKey("ontology_package.name"), nullable=False)
    branch: Mapped[str] = mapped_column(String(128), nullable=False)
    base_branch: Mapped[str] = mapped_column(String(128), default="main")
    base_schema_versions: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(32), default="open")
    created_by: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class OntologySchemaChangeModel(Base):
    __tablename__ = "ontology_schema_change"
    __table_args__ = (
        Index("ix_ontology_schema_change_branch", "branch_id"),
        UniqueConstraint(
            "branch_id",
            "change_type",
            "target_type",
            "property_key",
            "status",
            name="uq_ontology_schema_change_unique_status",
        ),
        CheckConstraint(
            "phase IN ('expand', 'migrate', 'contract')",
            name="ck_ontology_schema_change_phase",
        ),
        CheckConstraint(
            "status IN ('proposed', 'merged', 'rejected')",
            name="ck_ontology_schema_change_status",
        ),
    )

    id: Mapped[int] = mapped_column(ID_TYPE, primary_key=True, autoincrement=True)
    branch_id: Mapped[int] = mapped_column(ForeignKey("ontology_branch.id"), nullable=False)
    change_type: Mapped[str] = mapped_column(String(64), nullable=False)
    target_type: Mapped[str] = mapped_column(String(128), nullable=False)
    property_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    phase: Mapped[str] = mapped_column(String(32), nullable=False)
    impact: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(32), default="proposed")
    created_by: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)


class DeploymentSiteModel(Base):
    __tablename__ = "deployment_site"
    __table_args__ = (
        UniqueConstraint("tenant_key", "site_key", name="uq_deployment_site_tenant_site"),
        UniqueConstraint("id", "tenant_key", name="uq_deployment_site_id_tenant"),
        CheckConstraint("role IN ('primary', 'secondary', 'edge', 'audit')", name="ck_deployment_site_role"),
        CheckConstraint(
            "status IN ('planned', 'healthy', 'degraded', 'unreachable', 'draining')",
            name="ck_deployment_site_status",
        ),
        CheckConstraint("rpo_seconds >= 0", name="ck_deployment_site_rpo_nonnegative"),
        CheckConstraint("rto_seconds >= 0", name="ck_deployment_site_rto_nonnegative"),
        Index("ix_deployment_site_tenant_role", "tenant_key", "role"),
        Index("ix_deployment_site_tenant_status", "tenant_key", "status"),
    )

    id: Mapped[int] = mapped_column(ID_TYPE, primary_key=True, autoincrement=True)
    tenant_key: Mapped[str] = mapped_column(ForeignKey("tenant.key"), nullable=False)
    site_key: Mapped[str] = mapped_column(String(128), nullable=False)
    display_name: Mapped[str] = mapped_column(String(256), nullable=False)
    region: Mapped[str] = mapped_column(String(128), nullable=False)
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    rpo_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    rto_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    metadata_json: Mapped[dict] = mapped_column(JSON, default=dict)
    created_by: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class DeploymentHealthEvidenceModel(Base):
    __tablename__ = "deployment_health_evidence"
    __table_args__ = (
        ForeignKeyConstraint(
            ["site_id", "tenant_key"],
            ["deployment_site.id", "deployment_site.tenant_key"],
            name="fk_deployment_health_site_tenant",
        ),
        CheckConstraint(
            "status IN ('planned', 'healthy', 'degraded', 'unreachable', 'draining')",
            name="ck_deployment_health_status",
        ),
        CheckConstraint("replication_lag_seconds >= 0", name="ck_deployment_health_replication_lag_nonnegative"),
        CheckConstraint(
            "last_restore_duration_seconds IS NULL OR last_restore_duration_seconds >= 0",
            name="ck_deployment_health_restore_duration_nonnegative",
        ),
        Index("ix_deployment_health_site_observed", "site_id", "observed_at"),
        Index("ix_deployment_health_tenant_observed", "tenant_key", "observed_at"),
        Index("ix_deployment_health_audit_id", "audit_id"),
    )

    id: Mapped[int] = mapped_column(ID_TYPE, primary_key=True, autoincrement=True)
    tenant_key: Mapped[str] = mapped_column(ForeignKey("tenant.key"), nullable=False)
    site_id: Mapped[int] = mapped_column(ForeignKey("deployment_site.id"), nullable=False)
    site_key: Mapped[str] = mapped_column(String(128), nullable=False)
    observed_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    replication_lag_seconds: Mapped[float] = mapped_column(Float, nullable=False)
    last_restore_duration_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    rpo_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    rto_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    rpo_met: Mapped[bool] = mapped_column(Boolean, nullable=False)
    rto_met: Mapped[bool] = mapped_column(Boolean, nullable=False)
    evidence: Mapped[dict] = mapped_column(JSON, default=dict)
    evidence_hash: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    recorded_by: Mapped[str] = mapped_column(String(128), nullable=False)
    audit_id: Mapped[int] = mapped_column(ForeignKey("audit_log.id"), nullable=False)


class DeploymentRecoveryPlanModel(Base):
    __tablename__ = "deployment_recovery_plan"
    __table_args__ = (
        UniqueConstraint("tenant_key", "plan_key", name="uq_deployment_recovery_plan_tenant_plan"),
        UniqueConstraint("id", "tenant_key", name="uq_deployment_recovery_plan_id_tenant"),
        ForeignKeyConstraint(
            ["primary_site_id", "tenant_key"],
            ["deployment_site.id", "deployment_site.tenant_key"],
            name="fk_recovery_plan_primary_site_tenant",
        ),
        ForeignKeyConstraint(
            ["recovery_site_id", "tenant_key"],
            ["deployment_site.id", "deployment_site.tenant_key"],
            name="fk_recovery_plan_recovery_site_tenant",
        ),
        CheckConstraint("primary_site_id <> recovery_site_id", name="ck_recovery_plan_distinct_sites"),
        CheckConstraint("status IN ('active', 'retired')", name="ck_deployment_recovery_plan_status"),
        CheckConstraint("rpo_seconds >= 0", name="ck_deployment_recovery_plan_rpo_nonnegative"),
        CheckConstraint("rto_seconds >= 0", name="ck_deployment_recovery_plan_rto_nonnegative"),
        Index("ix_deployment_recovery_plan_tenant_status", "tenant_key", "status"),
    )

    id: Mapped[int] = mapped_column(ID_TYPE, primary_key=True, autoincrement=True)
    tenant_key: Mapped[str] = mapped_column(ForeignKey("tenant.key"), nullable=False)
    plan_key: Mapped[str] = mapped_column(String(128), nullable=False)
    display_name: Mapped[str] = mapped_column(String(256), nullable=False)
    primary_site_id: Mapped[int] = mapped_column(ForeignKey("deployment_site.id"), nullable=False)
    primary_site_key: Mapped[str] = mapped_column(String(128), nullable=False)
    recovery_site_id: Mapped[int] = mapped_column(ForeignKey("deployment_site.id"), nullable=False)
    recovery_site_key: Mapped[str] = mapped_column(String(128), nullable=False)
    rpo_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    rto_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    runbook: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(32), default="active")
    created_by: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class DeploymentRecoveryRunModel(Base):
    __tablename__ = "deployment_recovery_run"
    __table_args__ = (
        ForeignKeyConstraint(
            ["plan_id", "tenant_key"],
            ["deployment_recovery_plan.id", "deployment_recovery_plan.tenant_key"],
            name="fk_recovery_run_plan_tenant",
        ),
        CheckConstraint("status IN ('passed', 'failed', 'partial')", name="ck_deployment_recovery_run_status"),
        CheckConstraint("backup_lag_seconds >= 0", name="ck_deployment_recovery_run_backup_lag_nonnegative"),
        CheckConstraint("restore_duration_seconds >= 0", name="ck_deployment_recovery_run_restore_nonnegative"),
        Index("ix_deployment_recovery_run_plan_recorded", "plan_id", "recorded_at"),
        Index("ix_deployment_recovery_run_tenant_recorded", "tenant_key", "recorded_at"),
        Index("ix_deployment_recovery_run_audit_id", "audit_id"),
    )

    id: Mapped[int] = mapped_column(ID_TYPE, primary_key=True, autoincrement=True)
    tenant_key: Mapped[str] = mapped_column(ForeignKey("tenant.key"), nullable=False)
    plan_id: Mapped[int] = mapped_column(ForeignKey("deployment_recovery_plan.id"), nullable=False)
    plan_key: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    backup_lag_seconds: Mapped[float] = mapped_column(Float, nullable=False)
    restore_duration_seconds: Mapped[float] = mapped_column(Float, nullable=False)
    rpo_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    rto_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    rpo_met: Mapped[bool] = mapped_column(Boolean, nullable=False)
    rto_met: Mapped[bool] = mapped_column(Boolean, nullable=False)
    evidence: Mapped[dict] = mapped_column(JSON, default=dict)
    evidence_hash: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    recorded_by: Mapped[str] = mapped_column(String(128), nullable=False)
    recorded_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)
    audit_id: Mapped[int] = mapped_column(ForeignKey("audit_log.id"), nullable=False)


class ComplianceEvidenceBundleModel(Base):
    __tablename__ = "compliance_evidence_bundle"
    __table_args__ = (
        UniqueConstraint("tenant_key", "bundle_key", name="uq_compliance_bundle_tenant_key"),
        CheckConstraint("scope IN ('platform_resilience')", name="ck_compliance_bundle_scope"),
        CheckConstraint("status IN ('passed', 'failed')", name="ck_compliance_bundle_status"),
        Index("ix_compliance_bundle_tenant_generated", "tenant_key", "generated_at"),
        Index("ix_compliance_bundle_audit_id", "audit_id"),
    )

    id: Mapped[int] = mapped_column(ID_TYPE, primary_key=True, autoincrement=True)
    tenant_key: Mapped[str] = mapped_column(ForeignKey("tenant.key"), nullable=False)
    bundle_key: Mapped[str] = mapped_column(String(128), nullable=False)
    scope: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    controls: Mapped[dict] = mapped_column(JSON, default=dict)
    evidence: Mapped[dict] = mapped_column(JSON, default=dict)
    evidence_hash: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    generated_by: Mapped[str] = mapped_column(String(128), nullable=False)
    generated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)
    audit_id: Mapped[int] = mapped_column(ForeignKey("audit_log.id"), nullable=False)


class PolicyBindingModel(Base):
    __tablename__ = "policy_binding"
    id: Mapped[int] = mapped_column(ID_TYPE, primary_key=True, autoincrement=True)
    subject: Mapped[dict] = mapped_column(JSON)
    resource: Mapped[dict] = mapped_column(JSON)
    effect: Mapped[str] = mapped_column(String(32))
    condition: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    purpose: Mapped[str | None] = mapped_column(String(128), nullable=True)


class SourceRegistryModel(Base):
    __tablename__ = "source_registry"
    __table_args__ = (
        CheckConstraint("kind IN ('csv', 'jdbc', 'rest')", name="ck_source_registry_kind"),
        CheckConstraint(
            "classification IN ('public', 'internal', 'confidential', 'secret')",
            name="ck_source_registry_classification",
        ),
        Index("ix_source_registry_kind", "kind"),
    )

    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    kind: Mapped[str] = mapped_column(String(32))
    display_name: Mapped[str] = mapped_column(String(256))
    config: Mapped[dict] = mapped_column(JSON, default=dict)
    classification: Mapped[str] = mapped_column(String(32), default="internal")
    created_by: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)


class MappingSpecModel(Base):
    __tablename__ = "mapping_spec"
    __table_args__ = (
        Index("ix_mapping_spec_mapping_id", "mapping_id"),
        Index("ix_mapping_spec_source_key", "source_key"),
    )

    mapping_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    mapping_id: Mapped[str] = mapped_column(String(128))
    source_key: Mapped[str] = mapped_column(ForeignKey("source_registry.key"), nullable=False)
    target_type: Mapped[str] = mapped_column(ForeignKey("object_type.key"), nullable=False)
    spec: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)


class RawBatchModel(Base):
    __tablename__ = "raw_batch"
    __table_args__ = (
        CheckConstraint("status IN ('landed', 'quarantined', 'rejected')", name="ck_raw_batch_status"),
        Index("ix_raw_batch_source_key_created_at", "source_key", "created_at"),
    )

    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    source_key: Mapped[str] = mapped_column(ForeignKey("source_registry.key"), index=True)
    source_version: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(32), default="landed")
    row_count: Mapped[int] = mapped_column(Integer, default=0)
    provenance: Mapped[dict] = mapped_column(JSON, default=dict)
    created_by: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)


class RawRowModel(Base):
    __tablename__ = "raw_row"
    __table_args__ = (
        UniqueConstraint("batch_key", "ordinal", name="uq_raw_row_batch_ordinal"),
        Index("ix_raw_row_batch_key", "batch_key"),
    )

    id: Mapped[int] = mapped_column(ID_TYPE, primary_key=True, autoincrement=True)
    batch_key: Mapped[str] = mapped_column(ForeignKey("raw_batch.key"), nullable=False)
    source_key: Mapped[str] = mapped_column(ForeignKey("source_registry.key"), nullable=False)
    ordinal: Mapped[int] = mapped_column(Integer)
    data: Mapped[dict] = mapped_column(JSON, default=dict)
    provenance: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(32), default="landed")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)


class RawQualityDecisionModel(Base):
    __tablename__ = "raw_quality_decision"
    __table_args__ = (
        UniqueConstraint("batch_key", "row_ordinal", "rule_version", name="uq_quality_decision_batch_row_version"),
        ForeignKeyConstraint(
            ["batch_key", "row_ordinal"],
            ["raw_row.batch_key", "raw_row.ordinal"],
            name="fk_quality_decision_raw_row_batch_ordinal",
        ),
        CheckConstraint("status IN ('clean', 'quarantined', 'rejected')", name="ck_quality_decision_status"),
        Index("ix_quality_decision_batch_key", "batch_key"),
    )

    id: Mapped[int] = mapped_column(ID_TYPE, primary_key=True, autoincrement=True)
    batch_key: Mapped[str] = mapped_column(ForeignKey("raw_batch.key"), nullable=False)
    source_key: Mapped[str] = mapped_column(ForeignKey("source_registry.key"), nullable=False)
    row_id: Mapped[int] = mapped_column(ForeignKey("raw_row.id"), nullable=False)
    row_ordinal: Mapped[int] = mapped_column(Integer)
    rule_version: Mapped[str] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(32))
    failed_rules: Mapped[list] = mapped_column(JSON, default=list)
    decided_by: Mapped[str] = mapped_column(String(128))
    decided_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)


class EntityResolutionCandidateModel(Base):
    __tablename__ = "entity_resolution_candidate"
    __table_args__ = (
        UniqueConstraint("left_rid", "right_rid", "match_version", name="uq_er_candidate_pair_version"),
        CheckConstraint("left_rid <> right_rid", name="ck_er_candidate_distinct_rids"),
        CheckConstraint("confidence > 0 AND confidence < 1", name="ck_er_candidate_confidence_range"),
        CheckConstraint("match_kind IN ('weak')", name="ck_er_candidate_match_kind"),
        CheckConstraint(
            "relation IN ('same_as', 'possibly_same_as', 'conflicts_with', 'supersedes')",
            name="ck_er_candidate_relation",
        ),
        CheckConstraint("score_band IN ('auto', 'review', 'reject')", name="ck_er_candidate_score_band"),
        CheckConstraint("status IN ('pending', 'accepted')", name="ck_er_candidate_status"),
        Index("ix_er_candidate_status_created_at", "status", "created_at"),
        Index("ix_er_candidate_left_rid", "left_rid"),
        Index("ix_er_candidate_right_rid", "right_rid"),
    )

    id: Mapped[int] = mapped_column(ID_TYPE, primary_key=True, autoincrement=True)
    object_type: Mapped[str] = mapped_column(ForeignKey("object_type.key"), nullable=False)
    left_rid: Mapped[str] = mapped_column(ForeignKey("obj.rid"), nullable=False)
    right_rid: Mapped[str] = mapped_column(ForeignKey("obj.rid"), nullable=False)
    match_kind: Mapped[str] = mapped_column(String(32))
    relation: Mapped[str] = mapped_column(String(32), default="possibly_same_as")
    status: Mapped[str] = mapped_column(String(32), default="pending")
    confidence: Mapped[float] = mapped_column(Float)
    reason: Mapped[dict] = mapped_column(JSON, default=dict)
    features: Mapped[dict] = mapped_column(JSON, default=dict)
    evidence: Mapped[dict] = mapped_column(JSON, default=dict)
    score_band: Mapped[str] = mapped_column(String(32), default="review")
    match_version: Mapped[str] = mapped_column(String(128))
    created_by: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)


# ---------------------------------------------------------------- instances
class ObjectModel(Base):
    __tablename__ = "obj"
    __table_args__ = (Index("ix_obj_tenant_type", "tenant_key", "type"),)

    rid: Mapped[str] = mapped_column(String(128), primary_key=True, default=_uuid)
    tenant_key: Mapped[str] = mapped_column(ForeignKey("tenant.key"), nullable=False, default="default")
    type: Mapped[str] = mapped_column(ForeignKey("object_type.key"), index=True)
    primary_key: Mapped[dict] = mapped_column(JSON, default=dict)
    properties: Mapped[dict] = mapped_column(JSON, default=dict)
    security: Mapped[dict] = mapped_column(JSON, default=dict)  # {classification, policyTags:[]}
    provenance: Mapped[dict] = mapped_column(JSON, default=dict)
    version: Mapped[int] = mapped_column(Integer, default=1)
    deleted: Mapped[bool] = mapped_column(Boolean, default=False)
    valid_time: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)
    system_time: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)


class LinkModel(Base):
    __tablename__ = "obj_link"
    __table_args__ = (UniqueConstraint("from_rid", "link_type", "to_rid", name="uq_obj_link_from_type_to"),)

    id: Mapped[int] = mapped_column(ID_TYPE, primary_key=True, autoincrement=True)
    from_rid: Mapped[str] = mapped_column(String(128), index=True)
    link_type: Mapped[str] = mapped_column(ForeignKey("link_type.key"), index=True)
    to_rid: Mapped[str] = mapped_column(String(128), index=True)
    valid_from: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    valid_to: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


# ---------------------------------------------------------------- event store
class EditLogModel(Base):
    """Append-only event store. Every change to a fact is one typed Edit."""

    __tablename__ = "edit_log"
    __table_args__ = (
        Index(
            "uq_edit_log_idempotency_key",
            "idempotency_key",
            unique=True,
            sqlite_where=text("idempotency_key IS NOT NULL"),
            postgresql_where=text("idempotency_key IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(ID_TYPE, primary_key=True, autoincrement=True)
    op: Mapped[str] = mapped_column(String(32))  # create|modify|link|unlink|delete
    target_rid: Mapped[str | None] = mapped_column(String(128), nullable=True)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    action_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    actor: Mapped[str] = mapped_column(String(128))
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    ts: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)


class AuditLogModel(Base):
    """Immutable audit. One row per Action invocation (human or AI agent)."""

    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(ID_TYPE, primary_key=True, autoincrement=True)
    ts: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)
    actor: Mapped[str] = mapped_column(String(128))
    is_agent: Mapped[bool] = mapped_column(Boolean, default=False)
    action_key: Mapped[str] = mapped_column(String(128))
    purpose: Mapped[str | None] = mapped_column(String(128), nullable=True)
    decision: Mapped[dict] = mapped_column(JSON, default=dict)  # policy decision detail
    edits: Mapped[list] = mapped_column(JSON, default=list)  # applied edits
    simulation: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(32))  # applied|simulated|denied|pending_approval
    prev_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    row_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)


class ApprovalRequestModel(Base):
    __tablename__ = "approval_request"
    __table_args__ = (
        CheckConstraint("status IN ('pending', 'approved', 'rejected')", name="ck_approval_request_status"),
        Index(
            "uq_approval_request_pending_idempotency_key",
            "idempotency_key",
            unique=True,
            sqlite_where=text("status = 'pending' AND idempotency_key IS NOT NULL"),
            postgresql_where=text("status = 'pending' AND idempotency_key IS NOT NULL"),
        ),
        Index("ix_approval_request_status_created_at", "status", "created_at"),
        Index("ix_approval_request_action_key", "action_key"),
    )

    id: Mapped[int] = mapped_column(ID_TYPE, primary_key=True, autoincrement=True)
    action_key: Mapped[str] = mapped_column(String(128), nullable=False)
    requested_by: Mapped[str] = mapped_column(String(128), nullable=False)
    request_input: Mapped[dict] = mapped_column(JSON, default=dict)
    purpose: Mapped[str | None] = mapped_column(String(128), nullable=True)
    simulation: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(32), default="pending")
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    audit_id: Mapped[int | None] = mapped_column(ForeignKey("audit_log.id"), nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)
    decided_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    decided_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class IamAccessGrantModel(Base):
    __tablename__ = "iam_access_grant"

    person_rid: Mapped[str] = mapped_column(String(128), primary_key=True)
    asset_rid: Mapped[str] = mapped_column(String(128), primary_key=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)


class WritebackAttemptModel(Base):
    __tablename__ = "writeback_attempt"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_writeback_attempt_idempotency_key"),
        Index("ix_writeback_attempt_outbox_id", "outbox_id"),
        Index("ix_writeback_attempt_status", "status"),
    )

    id: Mapped[int] = mapped_column(ID_TYPE, primary_key=True, autoincrement=True)
    adapter: Mapped[str] = mapped_column(String(64), nullable=False)
    outbox_id: Mapped[int] = mapped_column(ForeignKey("outbox.id"), nullable=False)
    action_key: Mapped[str] = mapped_column(String(128), nullable=False)
    target: Mapped[dict] = mapped_column(JSON, default=dict)
    idempotency_key: Mapped[str] = mapped_column(String(256), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    result: Mapped[dict] = mapped_column(JSON, default=dict)
    attempted_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)


class ObjectSetSubscriptionModel(Base):
    __tablename__ = "objectset_subscription"

    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    display_name: Mapped[str] = mapped_column(String(256))
    owner: Mapped[str] = mapped_column(String(128), nullable=False)
    base_type: Mapped[str] = mapped_column(String(128), nullable=False)
    pipeline: Mapped[list] = mapped_column(JSON, default=list)
    actor: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)
    last_evaluated_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class WorkbenchObjectSetModel(Base):
    __tablename__ = "workbench_objectset"
    __table_args__ = (
        UniqueConstraint("owner", "key", name="uq_workbench_objectset_owner_key"),
        Index("ix_workbench_objectset_owner", "owner"),
    )

    id: Mapped[int] = mapped_column(ID_TYPE, primary_key=True, autoincrement=True)
    key: Mapped[str] = mapped_column(String(128), nullable=False)
    display_name: Mapped[str] = mapped_column(String(256), nullable=False)
    owner: Mapped[str] = mapped_column(String(128), nullable=False)
    base_type: Mapped[str] = mapped_column(ForeignKey("object_type.key"), nullable=False)
    pipeline: Mapped[list] = mapped_column(JSON, default=list)
    shared_with: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class AlertEventModel(Base):
    __tablename__ = "alert_event"
    __table_args__ = (
        UniqueConstraint("subscription_key", "object_rid", name="uq_alert_event_subscription_object"),
        Index("ix_alert_event_subscription_key", "subscription_key"),
        Index("ix_alert_event_status_created_at", "status", "created_at"),
    )

    id: Mapped[int] = mapped_column(ID_TYPE, primary_key=True, autoincrement=True)
    subscription_key: Mapped[str] = mapped_column(ForeignKey("objectset_subscription.key"), nullable=False)
    object_rid: Mapped[str] = mapped_column(ForeignKey("obj.rid"), nullable=False)
    object_type: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="queued")
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)


class WorkbenchCommentModel(Base):
    __tablename__ = "workbench_comment"
    __table_args__ = (
        Index("ix_workbench_comment_alert_id_created_at", "alert_id", "created_at"),
        Index("ix_workbench_comment_object_rid_created_at", "object_rid", "created_at"),
    )

    id: Mapped[int] = mapped_column(ID_TYPE, primary_key=True, autoincrement=True)
    alert_id: Mapped[int | None] = mapped_column(ForeignKey("alert_event.id"), nullable=True)
    object_rid: Mapped[str | None] = mapped_column(ForeignKey("obj.rid"), nullable=True)
    author: Mapped[str] = mapped_column(String(128), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)


class OutboxModel(Base):
    __tablename__ = "outbox"
    __table_args__ = (Index("ix_outbox_published_id", "published", "id"),)
    id: Mapped[int] = mapped_column(ID_TYPE, primary_key=True, autoincrement=True)
    topic: Mapped[str] = mapped_column(String(256))
    payload: Mapped[dict] = mapped_column(JSON)
    published: Mapped[bool] = mapped_column(Boolean, default=False)
    ts: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)


class ProjectionCheckpointModel(Base):
    __tablename__ = "projection_checkpoint"

    name: Mapped[str] = mapped_column(String(128), primary_key=True)
    last_outbox_id: Mapped[int] = mapped_column(ID_TYPE, default=0)
    processed_count: Mapped[int] = mapped_column(Integer, default=0)
    lag_seconds: Mapped[float] = mapped_column(Float, default=0.0)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)


class ObjectSearchProjectionModel(Base):
    __tablename__ = "object_search_projection"
    __table_args__ = (
        Index("ix_object_search_projection_tenant_type", "tenant_key", "type"),
        Index("ix_object_search_projection_type", "type"),
        Index("ix_object_search_projection_projected_outbox_id", "projected_outbox_id"),
    )

    rid: Mapped[str] = mapped_column(ForeignKey("obj.rid"), primary_key=True)
    tenant_key: Mapped[str] = mapped_column(ForeignKey("tenant.key"), nullable=False, default="default")
    type: Mapped[str] = mapped_column(String(128))
    primary_key: Mapped[dict] = mapped_column(JSON, default=dict)
    properties: Mapped[dict] = mapped_column(JSON, default=dict)
    property_classifications: Mapped[dict] = mapped_column(JSON, default=dict)
    security_tokens: Mapped[list] = mapped_column(JSON, default=list)
    security_token_count: Mapped[int] = mapped_column(Integer, default=0)
    security: Mapped[dict] = mapped_column(JSON, default=dict)
    deleted: Mapped[bool] = mapped_column(Boolean, default=False)
    projected_outbox_id: Mapped[int] = mapped_column(ForeignKey("outbox.id"), nullable=False)
    projected_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)


class OntologyVectorProjectionModel(Base):
    __tablename__ = "ontology_vector_projection"
    __table_args__ = (
        Index("ix_ontology_vector_projection_tenant_type", "tenant_key", "type"),
        Index("ix_ontology_vector_projection_type", "type"),
        Index("ix_ontology_vector_projection_projected_outbox_id", "projected_outbox_id"),
    )

    rid: Mapped[str] = mapped_column(ForeignKey("obj.rid"), primary_key=True)
    tenant_key: Mapped[str] = mapped_column(ForeignKey("tenant.key"), nullable=False, default="default")
    type: Mapped[str] = mapped_column(String(128), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    embedding: Mapped[list] = mapped_column(JSON, default=list)
    schema: Mapped[dict] = mapped_column(JSON, default=dict)
    content: Mapped[dict] = mapped_column(JSON, default=dict)
    property_classifications: Mapped[dict] = mapped_column(JSON, default=dict)
    security_tokens: Mapped[list] = mapped_column(JSON, default=list)
    security_token_count: Mapped[int] = mapped_column(Integer, default=0)
    security: Mapped[dict] = mapped_column(JSON, default=dict)
    provenance: Mapped[dict] = mapped_column(JSON, default=dict)
    deleted: Mapped[bool] = mapped_column(Boolean, default=False)
    projected_outbox_id: Mapped[int] = mapped_column(ForeignKey("outbox.id"), nullable=False)
    projected_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)


class GraphLinkProjectionModel(Base):
    __tablename__ = "graph_link_projection"
    __table_args__ = (
        UniqueConstraint("from_rid", "link_type", "to_rid", name="uq_graph_link_projection_edge"),
        Index("ix_graph_link_projection_tenant_type", "tenant_key", "link_type"),
        Index("ix_graph_link_projection_from_rid", "from_rid"),
        Index("ix_graph_link_projection_to_rid", "to_rid"),
        Index("ix_graph_link_projection_type", "link_type"),
        Index(
            "ix_graph_link_projection_tenant_from_type_deleted",
            "tenant_key",
            "from_rid",
            "link_type",
            "deleted",
        ),
        Index(
            "ix_graph_link_projection_tenant_to_type_deleted",
            "tenant_key",
            "to_rid",
            "link_type",
            "deleted",
        ),
        Index("ix_graph_link_projection_tenant_from_deleted", "tenant_key", "from_rid", "deleted"),
        Index("ix_graph_link_projection_tenant_to_deleted", "tenant_key", "to_rid", "deleted"),
    )

    id: Mapped[int] = mapped_column(ID_TYPE, primary_key=True, autoincrement=True)
    tenant_key: Mapped[str] = mapped_column(ForeignKey("tenant.key"), nullable=False, default="default")
    from_rid: Mapped[str] = mapped_column(ForeignKey("obj.rid"), nullable=False)
    link_type: Mapped[str] = mapped_column(String(128), nullable=False)
    to_rid: Mapped[str] = mapped_column(ForeignKey("obj.rid"), nullable=False)
    deleted: Mapped[bool] = mapped_column(Boolean, default=False)
    projected_outbox_id: Mapped[int] = mapped_column(ForeignKey("outbox.id"), nullable=False)
    projected_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)
