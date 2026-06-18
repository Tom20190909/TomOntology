from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
from dataclasses import dataclass
from typing import Annotated, Any, Literal, Protocol, cast

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from app.ai.agent import invoke_agent
from app.ai.rag import audit_rag_search, search_contexts
from app.api.deps import current_actor
from app.core import action_runtime, objectset, policy
from app.core.audit import verify_audit_chain, write_audit
from app.core.objectset import _materialize, _property_classifications, _visible_derived_security, _visible_links_of
from app.core.provenance import (
    explain_derived_property,
    explain_materialized_property,
    explain_rule_conclusion,
    public_object_provenance,
)
from app.db import get_db
from app.entity_resolution.evidence import graph_target_rids, sanitize_candidate_evidence
from app.ingest.csv_connector import pull_csv_source
from app.ingest.jdbc_connector import pull_jdbc_source
from app.ingest.rest_connector import pull_rest_source
from app.models import (
    ActionTypeModel,
    AgentAutonomyEvalGateModel,
    AgentEvalReportModel,
    AgentToolBindingModel,
    AlertEventModel,
    ApprovalRequestModel,
    AuditLogModel,
    ComplianceEvidenceBundleModel,
    DeploymentHealthEvidenceModel,
    DeploymentRecoveryPlanModel,
    DeploymentRecoveryRunModel,
    DeploymentSiteModel,
    EditLogModel,
    EntityResolutionCandidateModel,
    GraphLinkProjectionModel,
    ObjectModel,
    ObjectSetSubscriptionModel,
    ObjectTypeModel,
    OntologyBranchModel,
    OntologyPackageModel,
    OntologySchemaChangeModel,
    PropertyTypeModel,
    RawBatchModel,
    SourceRegistryModel,
    TenantModel,
    TenantPackageInstallModel,
    WorkbenchCommentModel,
    WorkbenchObjectSetModel,
    WritebackAttemptModel,
)
from app.schemas import (
    ActionInvoke,
    ActionResult,
    Actor,
    AgentAutonomyEvalGateCreate,
    AgentAutonomyEvalGateOut,
    AgentInvokeOut,
    AgentInvokeRequest,
    AgentToolListOut,
    AgentToolOut,
    ComplianceEvidenceBundleCreate,
    DeploymentHealthEvidenceCreate,
    DeploymentRecoveryPlanCreate,
    DeploymentRecoveryRunCreate,
    DeploymentSiteCreate,
    ObjectOut,
    ObjectSetOp,
    ObjectSetQuery,
    ObjectSetResult,
    OntologyBranchCreate,
    OntologyRagContextOut,
    OntologyRagSearch,
    OntologyRagSearchOut,
    OntologySchemaChangeCreate,
    PropertyProvenanceOut,
    RawBatchCreate,
    RawBatchOut,
    SourceCreate,
    SourceOut,
    WorkbenchActionConsoleCopilot,
    WorkbenchActionConsolePreview,
    WorkbenchBatchActionPreview,
    WorkbenchCommentCreate,
    WorkbenchObjectSetCreate,
    WorkbenchObjectSetListOut,
    WorkbenchObjectSetOut,
    WorkbenchObjectSetShare,
)

router = APIRouter()
DbSession = Annotated[Session, Depends(get_db)]
CurrentActor = Annotated[Actor, Depends(current_actor)]
COMPLIANCE_EVIDENCE_MAX_AGE_SECONDS = 24 * 60 * 60
AUTONOMY_EVAL_GATE_RECORD_ACTION = "ai.autonomy.eval_gate.record"
AUTONOMY_EVAL_REQUIRED_THRESHOLDS = {
    "tool_permission_accuracy": 0.99,
    "unauthorized_access_block_rate": 1.0,
}


@dataclass(frozen=True)
class WorkbenchGraphLink:
    from_rid: str
    link_type: str
    to_rid: str


def _stable_hash(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


@router.get("/health")
def health() -> dict:
    return {"status": "ok"}


# ----------------------------------------------------------------- platform
def _require_current_tenant(tenant_key: str, actor: Actor) -> None:
    if tenant_key != actor.tenant_id:
        raise HTTPException(404, "tenant not found")


def _tenant_or_404(db: Session, tenant_key: str, actor: Actor) -> TenantModel:
    _require_current_tenant(tenant_key, actor)
    tenant = db.get(TenantModel, tenant_key)
    if tenant is None or tenant.status != "active":
        raise HTTPException(404, "tenant not found")
    return tenant


def _require_tenant_admin(tenant_key: str, actor: Actor) -> None:
    _require_current_tenant(tenant_key, actor)
    if "admin" not in actor.roles:
        raise HTTPException(403, "tenant package install requires admin role")


def _package_install_out(install: TenantPackageInstallModel) -> dict[str, Any]:
    return {
        "tenant_key": install.tenant_key,
        "package_name": install.package_name,
        "package_version": install.package_version,
        "installed_by": install.installed_by,
        "installed_at": install.installed_at.isoformat(),
    }


def _deployment_health_out(health: DeploymentHealthEvidenceModel | None) -> dict[str, Any] | None:
    if health is None:
        return None
    return {
        "id": health.id,
        "observed_at": health.observed_at.isoformat(),
        "status": health.status,
        "replication_lag_seconds": health.replication_lag_seconds,
        "last_restore_duration_seconds": health.last_restore_duration_seconds,
        "rpo_seconds": health.rpo_seconds,
        "rto_seconds": health.rto_seconds,
        "rpo_met": health.rpo_met,
        "rto_met": health.rto_met,
        "evidence": health.evidence,
        "evidence_hash": health.evidence_hash,
        "recorded_by": health.recorded_by,
        "audit_id": health.audit_id,
    }


def _deployment_site_out(
    site: DeploymentSiteModel,
    health: DeploymentHealthEvidenceModel | None,
) -> dict[str, Any]:
    return {
        "id": site.id,
        "tenant_key": site.tenant_key,
        "site_key": site.site_key,
        "display_name": site.display_name,
        "region": site.region,
        "role": site.role,
        "status": site.status,
        "rpo_seconds": site.rpo_seconds,
        "rto_seconds": site.rto_seconds,
        "created_by": site.created_by,
        "created_at": site.created_at.isoformat(),
        "updated_at": site.updated_at.isoformat(),
        "health": _deployment_health_out(health),
        "audit_id": health.audit_id if health is not None else None,
    }


def _latest_deployment_health(db: Session, site_id: int) -> DeploymentHealthEvidenceModel | None:
    return (
        db.execute(
            select(DeploymentHealthEvidenceModel)
            .where(DeploymentHealthEvidenceModel.site_id == site_id)
            .order_by(DeploymentHealthEvidenceModel.observed_at.desc(), DeploymentHealthEvidenceModel.id.desc())
            .limit(1)
        )
        .scalars()
        .one_or_none()
    )


def _deployment_site_by_key_or_404(db: Session, tenant_key: str, site_key: str) -> DeploymentSiteModel:
    site = db.execute(
        select(DeploymentSiteModel).where(
            DeploymentSiteModel.tenant_key == tenant_key,
            DeploymentSiteModel.site_key == site_key,
        )
    ).scalar_one_or_none()
    if site is None:
        raise HTTPException(404, "deployment site not found")
    return site


def _latest_recovery_run(db: Session, plan_id: int) -> DeploymentRecoveryRunModel | None:
    return (
        db.execute(
            select(DeploymentRecoveryRunModel)
            .where(DeploymentRecoveryRunModel.plan_id == plan_id)
            .order_by(DeploymentRecoveryRunModel.recorded_at.desc(), DeploymentRecoveryRunModel.id.desc())
            .limit(1)
        )
        .scalars()
        .one_or_none()
    )


def _age_seconds(value: dt.datetime, now: dt.datetime) -> float:
    if value.tzinfo is None:
        value = value.replace(tzinfo=dt.UTC)
    return max(0.0, (now - value.astimezone(dt.UTC)).total_seconds())


def _recovery_run_out(run: DeploymentRecoveryRunModel | None) -> dict[str, Any] | None:
    if run is None:
        return None
    return {
        "id": run.id,
        "status": run.status,
        "backup_lag_seconds": run.backup_lag_seconds,
        "restore_duration_seconds": run.restore_duration_seconds,
        "rpo_seconds": run.rpo_seconds,
        "rto_seconds": run.rto_seconds,
        "rpo_met": run.rpo_met,
        "rto_met": run.rto_met,
        "evidence": run.evidence,
        "evidence_hash": run.evidence_hash,
        "recorded_by": run.recorded_by,
        "recorded_at": run.recorded_at.isoformat(),
        "audit_id": run.audit_id,
    }


def _recovery_plan_out(
    plan: DeploymentRecoveryPlanModel,
    latest_run: DeploymentRecoveryRunModel | None,
    audit_id: int | None = None,
) -> dict[str, Any]:
    return {
        "id": plan.id,
        "tenant_key": plan.tenant_key,
        "plan_key": plan.plan_key,
        "display_name": plan.display_name,
        "primary_site_key": plan.primary_site_key,
        "recovery_site_key": plan.recovery_site_key,
        "rpo_seconds": plan.rpo_seconds,
        "rto_seconds": plan.rto_seconds,
        "runbook": plan.runbook,
        "status": plan.status,
        "created_by": plan.created_by,
        "created_at": plan.created_at.isoformat(),
        "updated_at": plan.updated_at.isoformat(),
        "latest_run": _recovery_run_out(latest_run),
        "audit_id": audit_id if audit_id is not None else (latest_run.audit_id if latest_run is not None else None),
    }


def _require_compliance_auditor(actor: Actor) -> None:
    if not policy.can_read_audit_logs(actor):
        raise HTTPException(403, "compliance evidence requires audit role")


def _require_resilience_reader(actor: Actor) -> None:
    if not policy.can_read_audit_logs(actor):
        raise HTTPException(403, "platform resilience evidence requires audit or admin role")


def _platform_resilience_controls(db: Session, tenant_key: str) -> dict[str, Any]:
    now = dt.datetime.now(dt.UTC)
    sites = (
        db.execute(
            select(DeploymentSiteModel)
            .where(DeploymentSiteModel.tenant_key == tenant_key)
            .order_by(DeploymentSiteModel.site_key)
        )
        .scalars()
        .all()
    )
    site_failures: list[str] = []
    missing_health: list[str] = []
    stale_sites: list[str] = []
    unhealthy_sites: list[str] = []
    for site in sites:
        health = _latest_deployment_health(db, site.id)
        if health is None:
            missing_health.append(site.site_key)
        elif _age_seconds(health.observed_at, now) > COMPLIANCE_EVIDENCE_MAX_AGE_SECONDS:
            stale_sites.append(site.site_key)
        elif health.status != "healthy":
            unhealthy_sites.append(site.site_key)
        elif not health.rpo_met or not health.rto_met:
            site_failures.append(site.site_key)

    plans = (
        db.execute(
            select(DeploymentRecoveryPlanModel)
            .where(
                DeploymentRecoveryPlanModel.tenant_key == tenant_key,
                DeploymentRecoveryPlanModel.status == "active",
            )
            .order_by(DeploymentRecoveryPlanModel.plan_key)
        )
        .scalars()
        .all()
    )
    missing_runs: list[str] = []
    failing_runs: list[str] = []
    stale_runs: list[str] = []
    for plan in plans:
        run = _latest_recovery_run(db, plan.id)
        if run is None:
            missing_runs.append(plan.plan_key)
        elif _age_seconds(run.recorded_at, now) > COMPLIANCE_EVIDENCE_MAX_AGE_SECONDS:
            stale_runs.append(plan.plan_key)
        elif run.status != "passed" or not run.rpo_met or not run.rto_met:
            failing_runs.append(plan.plan_key)

    deployment_sites_passed = bool(sites) and not any((missing_health, stale_sites, unhealthy_sites, site_failures))
    disaster_recovery_passed = bool(plans) and not any((missing_runs, stale_runs, failing_runs))
    return {
        "audit_chain": {
            "passed": verify_audit_chain(db),
        },
        "deployment_sites": {
            "passed": deployment_sites_passed,
            "checked": len(sites),
            "max_age_seconds": COMPLIANCE_EVIDENCE_MAX_AGE_SECONDS,
            "missing_health_site_keys": missing_health,
            "stale_site_keys": stale_sites,
            "unhealthy_site_keys": unhealthy_sites,
            "failing_site_keys": site_failures,
        },
        "disaster_recovery": {
            "passed": disaster_recovery_passed,
            "checked": len(plans),
            "max_age_seconds": COMPLIANCE_EVIDENCE_MAX_AGE_SECONDS,
            "missing_run_plan_keys": missing_runs,
            "stale_run_plan_keys": stale_runs,
            "failing_plan_keys": failing_runs,
        },
    }


def _compliance_bundle_out(bundle: ComplianceEvidenceBundleModel) -> dict[str, Any]:
    return {
        "id": bundle.id,
        "tenant_key": bundle.tenant_key,
        "bundle_key": bundle.bundle_key,
        "scope": bundle.scope,
        "status": bundle.status,
        "controls": bundle.controls,
        "evidence": bundle.evidence,
        "evidence_hash": bundle.evidence_hash,
        "generated_by": bundle.generated_by,
        "generated_at": bundle.generated_at.isoformat(),
        "audit_id": bundle.audit_id,
    }


@router.get("/platform/packages")
def list_platform_packages(db: DbSession) -> dict[str, Any]:
    packages = db.execute(select(OntologyPackageModel).order_by(OntologyPackageModel.name)).scalars().all()
    return {
        "packages": [
            {
                "name": package.name,
                "version": package.version,
                "owner": package.owner,
                "status": package.status,
                "branch": package.branch,
            }
            for package in packages
        ]
    }


@router.get("/platform/tenants/{tenant_key}/packages")
def list_tenant_package_installs(tenant_key: str, db: DbSession, actor: CurrentActor) -> dict[str, Any]:
    _tenant_or_404(db, tenant_key, actor)
    installs = (
        db.execute(
            select(TenantPackageInstallModel)
            .where(TenantPackageInstallModel.tenant_key == tenant_key)
            .order_by(TenantPackageInstallModel.package_name)
        )
        .scalars()
        .all()
    )
    return {"tenant_key": tenant_key, "installed": [_package_install_out(install) for install in installs]}


@router.post("/platform/tenants/{tenant_key}/packages/{package_name}/install", status_code=status.HTTP_201_CREATED)
def install_tenant_package(
    tenant_key: str,
    package_name: str,
    db: DbSession,
    actor: CurrentActor,
) -> dict[str, Any]:
    _tenant_or_404(db, tenant_key, actor)
    _require_tenant_admin(tenant_key, actor)
    package = db.get(OntologyPackageModel, package_name)
    if package is None or package.status not in {"published", "active"}:
        raise HTTPException(404, "ontology package not found")
    existing = db.execute(
        select(TenantPackageInstallModel).where(
            TenantPackageInstallModel.tenant_key == tenant_key,
            TenantPackageInstallModel.package_name == package_name,
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(409, "ontology package already installed for tenant")
    install = TenantPackageInstallModel(
        tenant_key=tenant_key,
        package_name=package.name,
        package_version=package.version,
        installed_by=actor.id,
    )
    db.add(install)
    db.commit()
    db.refresh(install)
    return _package_install_out(install)


@router.post("/platform/tenants/{tenant_key}/deployment-sites", status_code=status.HTTP_201_CREATED)
def register_deployment_site(
    tenant_key: str,
    payload: DeploymentSiteCreate,
    db: DbSession,
    actor: CurrentActor,
) -> dict[str, Any]:
    _tenant_or_404(db, tenant_key, actor)
    _require_tenant_admin(tenant_key, actor)
    existing = db.execute(
        select(DeploymentSiteModel).where(
            DeploymentSiteModel.tenant_key == tenant_key,
            DeploymentSiteModel.site_key == payload.site_key,
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(409, "deployment site already registered")

    site = DeploymentSiteModel(
        tenant_key=tenant_key,
        site_key=payload.site_key,
        display_name=payload.display_name,
        region=payload.region,
        role=payload.role,
        status=payload.status,
        rpo_seconds=payload.rpo_seconds,
        rto_seconds=payload.rto_seconds,
        created_by=actor.id,
    )
    db.add(site)
    db.flush()

    rpo_met = payload.replication_lag_seconds <= payload.rpo_seconds
    rto_met = (
        payload.last_restore_duration_seconds is not None
        and payload.last_restore_duration_seconds <= payload.rto_seconds
    )
    health_summary: dict[str, Any] = {
        "status": payload.status,
        "replication_lag_seconds": payload.replication_lag_seconds,
        "last_restore_duration_seconds": payload.last_restore_duration_seconds,
        "rpo_seconds": payload.rpo_seconds,
        "rto_seconds": payload.rto_seconds,
        "rpo_met": rpo_met,
        "rto_met": rto_met,
    }
    evidence_hash = _stable_hash(
        {
            "tenant_key": tenant_key,
            "site_key": payload.site_key,
            "health": health_summary,
            "evidence": payload.evidence,
        }
    )
    health_summary["evidence_hash"] = evidence_hash
    audit = write_audit(
        db,
        actor=actor.id,
        action_key="platform.deployment_site.register",
        purpose="platform_resilience",
        decision={
            "allowed": True,
            "tenant_key": tenant_key,
            "site_key": payload.site_key,
            "rpo_met": rpo_met,
            "rto_met": rto_met,
        },
        edits=[
            {
                "op": "register_deployment_site",
                "tenant_key": tenant_key,
                "site_key": payload.site_key,
                "region": payload.region,
                "role": payload.role,
            }
        ],
        simulation={"health": health_summary},
        status="recorded",
    )
    health = DeploymentHealthEvidenceModel(
        tenant_key=tenant_key,
        site_id=site.id,
        site_key=payload.site_key,
        status=payload.status,
        replication_lag_seconds=payload.replication_lag_seconds,
        last_restore_duration_seconds=payload.last_restore_duration_seconds,
        rpo_seconds=payload.rpo_seconds,
        rto_seconds=payload.rto_seconds,
        rpo_met=rpo_met,
        rto_met=rto_met,
        evidence=payload.evidence,
        evidence_hash=evidence_hash,
        recorded_by=actor.id,
        audit_id=audit.id,
    )
    db.add(health)
    db.commit()
    db.refresh(site)
    db.refresh(health)
    return _deployment_site_out(site, health)


@router.post(
    "/platform/tenants/{tenant_key}/deployment-sites/{site_key}/health-evidence",
    status_code=status.HTTP_201_CREATED,
)
def record_deployment_site_health(
    tenant_key: str,
    site_key: str,
    payload: DeploymentHealthEvidenceCreate,
    db: DbSession,
    actor: CurrentActor,
) -> dict[str, Any]:
    _tenant_or_404(db, tenant_key, actor)
    _require_tenant_admin(tenant_key, actor)
    site = _deployment_site_by_key_or_404(db, tenant_key, site_key)
    rpo_met = payload.replication_lag_seconds <= site.rpo_seconds
    rto_met = (
        payload.last_restore_duration_seconds is not None and payload.last_restore_duration_seconds <= site.rto_seconds
    )
    health_summary: dict[str, Any] = {
        "status": payload.status,
        "replication_lag_seconds": payload.replication_lag_seconds,
        "last_restore_duration_seconds": payload.last_restore_duration_seconds,
        "rpo_seconds": site.rpo_seconds,
        "rto_seconds": site.rto_seconds,
        "rpo_met": rpo_met,
        "rto_met": rto_met,
    }
    evidence_hash = _stable_hash(
        {
            "tenant_key": tenant_key,
            "site_key": site.site_key,
            "health": health_summary,
            "evidence": payload.evidence,
        }
    )
    health_summary["evidence_hash"] = evidence_hash
    audit = write_audit(
        db,
        actor=actor.id,
        action_key="platform.deployment_site.health_evidence",
        purpose="platform_resilience",
        decision={
            "allowed": True,
            "tenant_key": tenant_key,
            "site_key": site.site_key,
            "rpo_met": rpo_met,
            "rto_met": rto_met,
        },
        edits=[
            {
                "op": "record_deployment_health_evidence",
                "tenant_key": tenant_key,
                "site_key": site.site_key,
                "status": payload.status,
            }
        ],
        simulation={"health": health_summary},
        status="recorded",
    )
    site.status = payload.status
    site.updated_at = dt.datetime.now(dt.UTC)
    health = DeploymentHealthEvidenceModel(
        tenant_key=tenant_key,
        site_id=site.id,
        site_key=site.site_key,
        status=payload.status,
        replication_lag_seconds=payload.replication_lag_seconds,
        last_restore_duration_seconds=payload.last_restore_duration_seconds,
        rpo_seconds=site.rpo_seconds,
        rto_seconds=site.rto_seconds,
        rpo_met=rpo_met,
        rto_met=rto_met,
        evidence=payload.evidence,
        evidence_hash=evidence_hash,
        recorded_by=actor.id,
        audit_id=audit.id,
    )
    db.add(health)
    db.commit()
    db.refresh(site)
    db.refresh(health)
    return _deployment_site_out(site, health)


@router.get("/platform/tenants/{tenant_key}/deployment-sites")
def list_deployment_sites(tenant_key: str, db: DbSession, actor: CurrentActor) -> dict[str, Any]:
    _tenant_or_404(db, tenant_key, actor)
    _require_resilience_reader(actor)
    sites = (
        db.execute(
            select(DeploymentSiteModel)
            .where(DeploymentSiteModel.tenant_key == tenant_key)
            .order_by(DeploymentSiteModel.site_key)
        )
        .scalars()
        .all()
    )
    return {
        "tenant_key": tenant_key,
        "sites": [_deployment_site_out(site, _latest_deployment_health(db, site.id)) for site in sites],
    }


@router.post("/platform/tenants/{tenant_key}/dr-plans", status_code=status.HTTP_201_CREATED)
def create_recovery_plan(
    tenant_key: str,
    payload: DeploymentRecoveryPlanCreate,
    db: DbSession,
    actor: CurrentActor,
) -> dict[str, Any]:
    _tenant_or_404(db, tenant_key, actor)
    _require_tenant_admin(tenant_key, actor)
    existing = db.execute(
        select(DeploymentRecoveryPlanModel).where(
            DeploymentRecoveryPlanModel.tenant_key == tenant_key,
            DeploymentRecoveryPlanModel.plan_key == payload.plan_key,
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(409, "DR plan already exists")
    primary_site = _deployment_site_by_key_or_404(db, tenant_key, payload.primary_site_key)
    recovery_site = _deployment_site_by_key_or_404(db, tenant_key, payload.recovery_site_key)
    if primary_site.id == recovery_site.id:
        raise HTTPException(409, "DR plan requires distinct primary and recovery sites")
    if primary_site.role != "primary":
        raise HTTPException(409, "DR plan primary site must have primary role")
    if recovery_site.role not in {"secondary", "edge"}:
        raise HTTPException(409, "DR plan recovery site must have secondary or edge role")
    plan = DeploymentRecoveryPlanModel(
        tenant_key=tenant_key,
        plan_key=payload.plan_key,
        display_name=payload.display_name,
        primary_site_id=primary_site.id,
        primary_site_key=primary_site.site_key,
        recovery_site_id=recovery_site.id,
        recovery_site_key=recovery_site.site_key,
        rpo_seconds=payload.rpo_seconds,
        rto_seconds=payload.rto_seconds,
        runbook=payload.runbook,
        created_by=actor.id,
    )
    db.add(plan)
    db.flush()
    audit = write_audit(
        db,
        actor=actor.id,
        action_key="platform.dr_plan.register",
        purpose="platform_resilience",
        decision={
            "allowed": True,
            "tenant_key": tenant_key,
            "plan_key": payload.plan_key,
            "primary_site_key": primary_site.site_key,
            "recovery_site_key": recovery_site.site_key,
        },
        edits=[
            {
                "op": "register_dr_plan",
                "tenant_key": tenant_key,
                "plan_key": payload.plan_key,
                "primary_site_key": primary_site.site_key,
                "recovery_site_key": recovery_site.site_key,
            }
        ],
        simulation={"rpo_seconds": payload.rpo_seconds, "rto_seconds": payload.rto_seconds},
        status="recorded",
    )
    db.commit()
    db.refresh(plan)
    return _recovery_plan_out(plan, None, audit.id)


def _recovery_plan_or_404(db: Session, tenant_key: str, plan_key: str) -> DeploymentRecoveryPlanModel:
    plan = db.execute(
        select(DeploymentRecoveryPlanModel).where(
            DeploymentRecoveryPlanModel.tenant_key == tenant_key,
            DeploymentRecoveryPlanModel.plan_key == plan_key,
        )
    ).scalar_one_or_none()
    if plan is None:
        raise HTTPException(404, "DR plan not found")
    return plan


@router.get("/platform/tenants/{tenant_key}/dr-plans")
def list_recovery_plans(tenant_key: str, db: DbSession, actor: CurrentActor) -> dict[str, Any]:
    _tenant_or_404(db, tenant_key, actor)
    _require_resilience_reader(actor)
    plans = (
        db.execute(
            select(DeploymentRecoveryPlanModel)
            .where(DeploymentRecoveryPlanModel.tenant_key == tenant_key)
            .order_by(DeploymentRecoveryPlanModel.plan_key)
        )
        .scalars()
        .all()
    )
    return {
        "tenant_key": tenant_key,
        "plans": [_recovery_plan_out(plan, _latest_recovery_run(db, plan.id)) for plan in plans],
    }


@router.post("/platform/tenants/{tenant_key}/dr-plans/{plan_key}/runs", status_code=status.HTTP_201_CREATED)
def record_recovery_run(
    tenant_key: str,
    plan_key: str,
    payload: DeploymentRecoveryRunCreate,
    db: DbSession,
    actor: CurrentActor,
) -> dict[str, Any]:
    _tenant_or_404(db, tenant_key, actor)
    _require_tenant_admin(tenant_key, actor)
    plan = _recovery_plan_or_404(db, tenant_key, plan_key)
    rpo_met = payload.backup_lag_seconds <= plan.rpo_seconds
    rto_met = payload.restore_duration_seconds <= plan.rto_seconds
    run_summary: dict[str, Any] = {
        "status": payload.status,
        "backup_lag_seconds": payload.backup_lag_seconds,
        "restore_duration_seconds": payload.restore_duration_seconds,
        "rpo_seconds": plan.rpo_seconds,
        "rto_seconds": plan.rto_seconds,
        "rpo_met": rpo_met,
        "rto_met": rto_met,
    }
    evidence_hash = _stable_hash(
        {
            "tenant_key": tenant_key,
            "plan_key": plan.plan_key,
            "run": run_summary,
            "evidence": payload.evidence,
        }
    )
    run_summary["evidence_hash"] = evidence_hash
    audit = write_audit(
        db,
        actor=actor.id,
        action_key="platform.dr_run.record",
        purpose="platform_resilience",
        decision={
            "allowed": True,
            "tenant_key": tenant_key,
            "plan_key": plan.plan_key,
            "rpo_met": rpo_met,
            "rto_met": rto_met,
        },
        edits=[
            {
                "op": "record_dr_run",
                "tenant_key": tenant_key,
                "plan_key": plan.plan_key,
                "status": payload.status,
            }
        ],
        simulation={"run": run_summary},
        status="recorded",
    )
    run = DeploymentRecoveryRunModel(
        tenant_key=tenant_key,
        plan_id=plan.id,
        plan_key=plan.plan_key,
        status=payload.status,
        backup_lag_seconds=payload.backup_lag_seconds,
        restore_duration_seconds=payload.restore_duration_seconds,
        rpo_seconds=plan.rpo_seconds,
        rto_seconds=plan.rto_seconds,
        rpo_met=rpo_met,
        rto_met=rto_met,
        evidence=payload.evidence,
        evidence_hash=evidence_hash,
        recorded_by=actor.id,
        audit_id=audit.id,
    )
    db.add(run)
    db.commit()
    db.refresh(plan)
    db.refresh(run)
    return _recovery_plan_out(plan, run, audit.id)


@router.post("/platform/tenants/{tenant_key}/compliance/evidence-bundles", status_code=status.HTTP_201_CREATED)
def generate_compliance_evidence_bundle(
    tenant_key: str,
    payload: ComplianceEvidenceBundleCreate,
    db: DbSession,
    actor: CurrentActor,
) -> dict[str, Any]:
    _tenant_or_404(db, tenant_key, actor)
    _require_compliance_auditor(actor)
    existing = db.execute(
        select(ComplianceEvidenceBundleModel).where(
            ComplianceEvidenceBundleModel.tenant_key == tenant_key,
            ComplianceEvidenceBundleModel.bundle_key == payload.bundle_key,
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(409, "compliance evidence bundle already exists")

    controls = _platform_resilience_controls(db, tenant_key)
    passed = all(bool(control.get("passed")) for control in controls.values())
    status_value = "passed" if passed else "failed"
    controls_hash = _stable_hash(
        {
            "tenant_key": tenant_key,
            "bundle_key": payload.bundle_key,
            "scope": payload.scope,
            "controls": controls,
        }
    )
    audit = write_audit(
        db,
        actor=actor.id,
        action_key="platform.compliance.evidence_bundle",
        purpose="compliance_attestation",
        decision={
            "allowed": True,
            "tenant_key": tenant_key,
            "bundle_key": payload.bundle_key,
            "scope": payload.scope,
            "status": status_value,
        },
        edits=[
            {
                "op": "generate_compliance_evidence_bundle",
                "tenant_key": tenant_key,
                "bundle_key": payload.bundle_key,
                "scope": payload.scope,
            }
        ],
        simulation={"controls": controls, "controls_hash": controls_hash},
        status=status_value,
    )
    bundle = ComplianceEvidenceBundleModel(
        tenant_key=tenant_key,
        bundle_key=payload.bundle_key,
        scope=payload.scope,
        status=status_value,
        controls=controls,
        evidence={"control_count": len(controls), "controls_hash": controls_hash},
        evidence_hash=controls_hash,
        generated_by=actor.id,
        audit_id=audit.id,
    )
    db.add(bundle)
    db.commit()
    db.refresh(bundle)
    return _compliance_bundle_out(bundle)


def _installed_package_or_404(db: Session, tenant_key: str, package_name: str, actor: Actor) -> OntologyPackageModel:
    _tenant_or_404(db, tenant_key, actor)
    package = db.get(OntologyPackageModel, package_name)
    if package is None:
        raise HTTPException(404, "ontology package not found")
    installed = db.execute(
        select(TenantPackageInstallModel.id)
        .where(
            TenantPackageInstallModel.tenant_key == tenant_key,
            TenantPackageInstallModel.package_name == package_name,
        )
        .limit(1)
    ).scalar_one_or_none()
    if installed is None:
        raise HTTPException(404, "ontology package not installed for tenant")
    return package


def _installed_package_names(db: Session, tenant_key: str) -> list[str]:
    return [
        str(name)
        for name in db.execute(
            select(TenantPackageInstallModel.package_name)
            .where(TenantPackageInstallModel.tenant_key == tenant_key)
            .order_by(TenantPackageInstallModel.package_name)
        ).scalars()
    ]


def _package_visibility_clause(column: Any, package_names: set[str]) -> Any:
    if package_names:
        return or_(column.is_(None), column.in_(sorted(package_names)))
    return column.is_(None)


def _package_schema_versions(db: Session, package_name: str) -> dict[str, int]:
    rows = (
        db.execute(
            select(ObjectTypeModel.key, ObjectTypeModel.schema_ver).where(ObjectTypeModel.package == package_name)
        )
        .tuples()
        .all()
    )
    return {key: schema_ver for key, schema_ver in rows}


def _bump_object_type_schema_ver(db: Session, object_type_key: str) -> int:
    return int(
        db.execute(
            update(ObjectTypeModel)
            .where(ObjectTypeModel.key == object_type_key)
            .values(schema_ver=ObjectTypeModel.schema_ver + 1)
            .returning(ObjectTypeModel.schema_ver)
        ).scalar_one()
    )


def _property_type_out(row: PropertyTypeModel) -> dict[str, Any]:
    return {
        "key": row.key,
        "data_type": row.data_type,
        "cardinality": row.cardinality,
        "classification": row.classification,
        "write_mode": row.write_mode,
        "derived_expr": row.derived_expr,
        "source_mapping": row.source_mapping,
    }


def _branch_out(branch: OntologyBranchModel) -> dict[str, Any]:
    return {
        "id": branch.id,
        "tenant_key": branch.tenant_key,
        "package_name": branch.package_name,
        "branch": branch.branch,
        "base_branch": branch.base_branch,
        "base_schema_versions": branch.base_schema_versions,
        "status": branch.status,
        "created_by": branch.created_by,
        "created_at": branch.created_at.isoformat(),
        "updated_at": branch.updated_at.isoformat(),
    }


def _schema_change_out(branch: OntologyBranchModel, change: OntologySchemaChangeModel) -> dict[str, Any]:
    return {
        "id": change.id,
        "tenant_key": branch.tenant_key,
        "package_name": branch.package_name,
        "branch": branch.branch,
        "change_type": change.change_type,
        "target_type": change.target_type,
        "property_key": change.property_key,
        "payload": change.payload,
        "phase": change.phase,
        "impact": change.impact,
        "status": change.status,
        "created_by": change.created_by,
        "created_at": change.created_at.isoformat(),
    }


def _branch_or_404(
    db: Session,
    tenant_key: str,
    package_name: str,
    branch_name: str,
    actor: Actor,
) -> OntologyBranchModel:
    _installed_package_or_404(db, tenant_key, package_name, actor)
    branch = db.execute(
        select(OntologyBranchModel).where(
            OntologyBranchModel.tenant_key == tenant_key,
            OntologyBranchModel.package_name == package_name,
            OntologyBranchModel.branch == branch_name,
        )
    ).scalar_one_or_none()
    if branch is None:
        raise HTTPException(404, "ontology branch not found")
    return branch


def _object_count(db: Session, tenant_key: str, object_type: str) -> int:
    return int(
        db.scalar(
            select(func.count())
            .select_from(ObjectModel)
            .where(
                ObjectModel.tenant_key == tenant_key,
                ObjectModel.type == object_type,
                ObjectModel.deleted.is_(False),
            )
        )
        or 0
    )


def _property_populated_count(db: Session, tenant_key: str, object_type: str, property_key: str) -> int:
    rows = (
        db.execute(
            select(ObjectModel.properties).where(
                ObjectModel.tenant_key == tenant_key,
                ObjectModel.type == object_type,
                ObjectModel.deleted.is_(False),
            )
        )
        .scalars()
        .all()
    )
    return sum(1 for properties in rows if isinstance(properties, dict) and property_key in properties)


def _property_populated_count_global(db: Session, object_type: str, property_key: str) -> int:
    rows = (
        db.execute(
            select(ObjectModel.properties).where(
                ObjectModel.type == object_type,
                ObjectModel.deleted.is_(False),
            )
        )
        .scalars()
        .all()
    )
    return sum(1 for properties in rows if isinstance(properties, dict) and property_key in properties)


def _impact_for_schema_change(
    db: Session,
    tenant_key: str,
    package_name: str,
    req: OntologySchemaChangeCreate,
) -> tuple[str, dict[str, Any]]:
    object_type = db.get(ObjectTypeModel, req.target_type)
    if object_type is None or object_type.package != package_name:
        raise HTTPException(404, "object type not found in ontology package")
    existing_property = db.execute(
        select(PropertyTypeModel).where(
            PropertyTypeModel.object_type_key == req.target_type,
            PropertyTypeModel.key == req.property_key,
        )
    ).scalar_one_or_none()
    object_count = _object_count(db, tenant_key, req.target_type)
    base_impact: dict[str, Any] = {
        "object_type": req.target_type,
        "property_key": req.property_key,
        "object_count": object_count,
        "existing_property": existing_property is not None,
    }
    if req.change_type == "add_property":
        requires_backfill = bool(req.payload.get("required", False))
        return "expand", {
            **base_impact,
            "compatible": existing_property is None and not requires_backfill,
            "requires_backfill": requires_backfill,
            "reason": "new optional property" if not requires_backfill else "required property needs backfill",
        }
    if req.change_type == "remove_property":
        populated_count = _property_populated_count_global(db, req.target_type, req.property_key)
        return "contract", {
            **base_impact,
            "compatible": existing_property is not None and populated_count == 0,
            "populated_count": populated_count,
            "property": _property_type_out(existing_property) if existing_property is not None else None,
            "requires_backfill": populated_count > 0,
            "reason": "contract is safe only after all values are migrated away",
        }
    target_classification = str(req.payload.get("classification", "internal"))
    current_classification = existing_property.classification if existing_property is not None else None
    current_rank = policy.CLASSIFICATION_RANK.get(str(current_classification), -1)
    target_rank = policy.CLASSIFICATION_RANK.get(target_classification, -1)
    compatible = existing_property is not None and target_rank >= current_rank and target_rank >= 0
    return "migrate", {
        **base_impact,
        "compatible": compatible,
        "current_classification": current_classification,
        "target_classification": target_classification,
        "property": _property_type_out(existing_property) if existing_property is not None else None,
        "requires_backfill": False,
        "reason": (
            "classification can be raised in place"
            if compatible
            else "classification changes cannot lower sensitivity without an explicit migration"
        ),
    }


_ALLOWED_PROPERTY_DATA_TYPES = {"string", "int", "float", "bool", "datetime"}
_ALLOWED_PROPERTY_CLASSIFICATIONS = {"public", "internal", "confidential", "secret"}
_ALLOWED_PROPERTY_WRITE_MODES = {"pipeline-backed", "action-backed", "derived"}


def _property_fields_from_payload(payload: dict[str, Any]) -> dict[str, Any]:
    data_type = str(payload.get("data_type", "string"))
    classification = str(payload.get("classification", "internal"))
    write_mode = str(payload.get("write_mode", "pipeline-backed"))
    cardinality = str(payload.get("cardinality", "single"))
    derived_expr = payload.get("derived_expr")

    if data_type not in _ALLOWED_PROPERTY_DATA_TYPES:
        raise HTTPException(409, f"unsupported property data_type: {data_type}")
    if classification not in _ALLOWED_PROPERTY_CLASSIFICATIONS:
        raise HTTPException(409, f"unsupported property classification: {classification}")
    if write_mode not in _ALLOWED_PROPERTY_WRITE_MODES:
        raise HTTPException(409, f"unsupported property write_mode: {write_mode}")
    if write_mode == "derived" and not derived_expr:
        raise HTTPException(409, "derived properties require derived_expr")

    return {
        "data_type": data_type,
        "classification": classification,
        "write_mode": write_mode,
        "cardinality": cardinality,
        "derived_expr": str(derived_expr) if derived_expr is not None else None,
        "source_mapping": payload.get("source_mapping") if isinstance(payload.get("source_mapping"), dict) else None,
    }


def _property_fields_for_merge(change: OntologySchemaChangeModel) -> dict[str, Any]:
    payload = change.payload if isinstance(change.payload, dict) else {}
    return _property_fields_from_payload(payload)


def _schema_change_audit_edit(change: OntologySchemaChangeModel, op: str) -> dict[str, Any]:
    return {
        "op": op,
        "change_id": change.id,
        "change_type": change.change_type,
        "phase": change.phase,
        "object_type": change.target_type,
        "property_key": change.property_key,
    }


def _audit_op_for_schema_change(change: OntologySchemaChangeModel) -> str:
    if change.change_type == "add_property":
        return "add_property"
    if change.change_type == "remove_property":
        return "remove_property"
    return "change_property_classification"


@router.post(
    "/platform/tenants/{tenant_key}/packages/{package_name}/branches",
    status_code=status.HTTP_201_CREATED,
)
def create_ontology_branch(
    tenant_key: str,
    package_name: str,
    req: OntologyBranchCreate,
    db: DbSession,
    actor: CurrentActor,
) -> dict[str, Any]:
    _require_tenant_admin(tenant_key, actor)
    _installed_package_or_404(db, tenant_key, package_name, actor)
    existing = db.execute(
        select(OntologyBranchModel).where(
            OntologyBranchModel.tenant_key == tenant_key,
            OntologyBranchModel.package_name == package_name,
            OntologyBranchModel.branch == req.branch,
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(409, "ontology branch already exists")
    branch = OntologyBranchModel(
        tenant_key=tenant_key,
        package_name=package_name,
        branch=req.branch,
        base_branch=req.base_branch,
        base_schema_versions=_package_schema_versions(db, package_name),
        created_by=actor.id,
    )
    db.add(branch)
    db.commit()
    db.refresh(branch)
    return _branch_out(branch)


@router.get("/platform/tenants/{tenant_key}/packages/{package_name}/branches")
def list_ontology_branches(
    tenant_key: str,
    package_name: str,
    db: DbSession,
    actor: CurrentActor,
) -> dict[str, Any]:
    _installed_package_or_404(db, tenant_key, package_name, actor)
    branches = (
        db.execute(
            select(OntologyBranchModel)
            .where(
                OntologyBranchModel.tenant_key == tenant_key,
                OntologyBranchModel.package_name == package_name,
            )
            .order_by(OntologyBranchModel.created_at, OntologyBranchModel.branch)
        )
        .scalars()
        .all()
    )
    return {"tenant_key": tenant_key, "package_name": package_name, "branches": [_branch_out(row) for row in branches]}


@router.post(
    "/platform/tenants/{tenant_key}/packages/{package_name}/branches/{branch_name}/changes",
    status_code=status.HTTP_201_CREATED,
)
def propose_ontology_schema_change(
    tenant_key: str,
    package_name: str,
    branch_name: str,
    req: OntologySchemaChangeCreate,
    db: DbSession,
    actor: CurrentActor,
) -> dict[str, Any]:
    _require_tenant_admin(tenant_key, actor)
    branch = _branch_or_404(db, tenant_key, package_name, branch_name, actor)
    if branch.status != "open":
        raise HTTPException(409, "ontology branch is not open")
    phase, impact = _impact_for_schema_change(db, tenant_key, package_name, req)
    duplicate = db.execute(
        select(OntologySchemaChangeModel.id)
        .where(
            OntologySchemaChangeModel.branch_id == branch.id,
            OntologySchemaChangeModel.change_type == req.change_type,
            OntologySchemaChangeModel.target_type == req.target_type,
            OntologySchemaChangeModel.property_key == req.property_key,
            OntologySchemaChangeModel.status == "proposed",
        )
        .limit(1)
    ).scalar_one_or_none()
    if duplicate is not None:
        raise HTTPException(409, "ontology schema change already proposed")
    change = OntologySchemaChangeModel(
        branch_id=branch.id,
        change_type=req.change_type,
        target_type=req.target_type,
        property_key=req.property_key,
        payload=req.payload,
        phase=phase,
        impact=impact,
        created_by=actor.id,
    )
    db.add(change)
    db.commit()
    db.refresh(change)
    return _schema_change_out(branch, change)


@router.post("/platform/tenants/{tenant_key}/packages/{package_name}/branches/{branch_name}/merge")
def merge_ontology_branch(
    tenant_key: str,
    package_name: str,
    branch_name: str,
    db: DbSession,
    actor: CurrentActor,
) -> dict[str, Any]:
    _require_tenant_admin(tenant_key, actor)
    branch = _branch_or_404(db, tenant_key, package_name, branch_name, actor)
    if branch.status != "open":
        raise HTTPException(409, "ontology branch is not open")
    changes = (
        db.execute(
            select(OntologySchemaChangeModel)
            .where(
                OntologySchemaChangeModel.branch_id == branch.id,
                OntologySchemaChangeModel.status == "proposed",
            )
            .order_by(OntologySchemaChangeModel.id)
        )
        .scalars()
        .all()
    )
    if not changes:
        raise HTTPException(409, "ontology branch has no proposed changes")
    incompatible = [
        change
        for change in changes
        if not isinstance(change.impact, dict) or change.impact.get("compatible") is not True
    ]
    if incompatible:
        raise HTTPException(409, "ontology branch has incompatible schema changes")
    base_schema_versions = branch.base_schema_versions if isinstance(branch.base_schema_versions, dict) else {}
    target_types = {change.target_type for change in changes}
    for target_type in sorted(target_types):
        object_type = db.get(ObjectTypeModel, target_type)
        if object_type is None or object_type.package != package_name:
            raise HTTPException(409, "schema change target no longer belongs to ontology package")
        base_schema_ver = base_schema_versions.get(target_type)
        if not isinstance(base_schema_ver, int) or object_type.schema_ver != base_schema_ver:
            raise HTTPException(409, "schema drift detected; rebase ontology branch before merge")

    applied_changes: list[OntologySchemaChangeModel] = []
    phases: list[str] = []
    for change in changes:
        if change.property_key is None:
            raise HTTPException(409, "schema change property is required")
        object_type = db.get(ObjectTypeModel, change.target_type)
        if object_type is None or object_type.package != package_name:
            raise HTTPException(409, "schema change target no longer belongs to ontology package")
        existing_property = db.execute(
            select(PropertyTypeModel).where(
                PropertyTypeModel.object_type_key == change.target_type,
                PropertyTypeModel.key == change.property_key,
            )
        ).scalar_one_or_none()
        if change.change_type == "add_property" and change.phase == "expand":
            if existing_property is not None:
                raise HTTPException(409, "schema change no longer compatible")
            fields = _property_fields_for_merge(change)
            db.add(PropertyTypeModel(object_type_key=change.target_type, key=change.property_key, **fields))
        elif change.change_type == "remove_property" and change.phase == "contract":
            if existing_property is None:
                raise HTTPException(409, "schema change no longer compatible")
            populated_count = _property_populated_count_global(db, change.target_type, change.property_key)
            if populated_count > 0:
                raise HTTPException(409, "schema change no longer compatible")
            db.delete(existing_property)
        elif change.change_type == "change_property_classification" and change.phase == "migrate":
            if existing_property is None:
                raise HTTPException(409, "schema change no longer compatible")
            target_classification = str(change.payload.get("classification", "internal"))
            current_rank = policy.CLASSIFICATION_RANK.get(existing_property.classification, -1)
            target_rank = policy.CLASSIFICATION_RANK.get(target_classification, -1)
            if target_rank < current_rank or target_rank < 0:
                raise HTTPException(409, "schema change no longer compatible")
            existing_property.classification = target_classification
        else:
            raise HTTPException(409, "unsupported ontology schema change")
        _bump_object_type_schema_ver(db, change.target_type)
        change.status = "merged"
        applied_changes.append(change)
        if change.phase not in phases:
            phases.append(change.phase)

    branch.status = "merged"
    branch.updated_at = dt.datetime.now(dt.UTC)
    audit = write_audit(
        db,
        actor=actor.id,
        action_key="ontology.branch.merge",
        purpose="ontology_schema_governance",
        decision={
            "allowed": True,
            "tenant_key": tenant_key,
            "package_name": package_name,
            "branch": branch.branch,
            "phases": phases,
            "applied_changes": len(applied_changes),
        },
        edits=[_schema_change_audit_edit(change, _audit_op_for_schema_change(change)) for change in applied_changes],
        simulation={"impact": [change.impact for change in applied_changes]},
        status="merged",
    )
    db.commit()
    return {
        "tenant_key": tenant_key,
        "package_name": package_name,
        "branch": branch.branch,
        "status": branch.status,
        "phases": phases,
        "applied_changes": len(applied_changes),
        "audit_id": audit.id,
        "changes": [_schema_change_out(branch, change) for change in applied_changes],
    }


@router.post("/platform/tenants/{tenant_key}/packages/{package_name}/branches/{branch_name}/rollback")
def rollback_ontology_branch(
    tenant_key: str,
    package_name: str,
    branch_name: str,
    db: DbSession,
    actor: CurrentActor,
) -> dict[str, Any]:
    _require_tenant_admin(tenant_key, actor)
    branch = _branch_or_404(db, tenant_key, package_name, branch_name, actor)
    if branch.status != "merged":
        raise HTTPException(409, "only merged ontology branches can be rolled back")
    changes = (
        db.execute(
            select(OntologySchemaChangeModel)
            .where(
                OntologySchemaChangeModel.branch_id == branch.id,
                OntologySchemaChangeModel.status == "merged",
            )
            .order_by(OntologySchemaChangeModel.id)
        )
        .scalars()
        .all()
    )
    if not changes:
        raise HTTPException(409, "ontology branch has no merged changes to roll back")
    rollback_items: list[dict[str, Any]] = []
    for change in reversed(changes):
        if change.property_key is None:
            raise HTTPException(409, "schema change property is required")
        property_row = db.execute(
            select(PropertyTypeModel).where(
                PropertyTypeModel.object_type_key == change.target_type,
                PropertyTypeModel.key == change.property_key,
            )
        ).scalar_one_or_none()
        object_type = db.get(ObjectTypeModel, change.target_type)
        if object_type is None:
            raise HTTPException(409, "schema change target no longer matches main ontology")
        rollback_check: dict[str, Any] = {
            "change_id": change.id,
            "object_type": change.target_type,
            "property_key": change.property_key,
            "schema_ver_before": object_type.schema_ver,
        }
        if change.change_type == "add_property" and change.phase == "expand":
            if property_row is None:
                raise HTTPException(409, "schema change property no longer matches main ontology")
            populated_count = _property_populated_count_global(db, change.target_type, change.property_key)
            if populated_count > 0:
                raise HTTPException(409, "schema change has populated values and cannot be rolled back automatically")
            rollback_check.update(
                {
                    "property": _property_type_out(property_row),
                    "populated_count": populated_count,
                    "rollback_op": "remove_property",
                }
            )
            rollback_items.append({"change": change, "property_row": property_row, "check": rollback_check})
        elif change.change_type == "remove_property" and change.phase == "contract":
            if property_row is not None or not isinstance(change.impact, dict):
                raise HTTPException(409, "schema change property no longer matches main ontology")
            property_snapshot = change.impact.get("property")
            if not isinstance(property_snapshot, dict):
                raise HTTPException(409, "schema change rollback payload is missing")
            rollback_check.update(
                {
                    "property": property_snapshot,
                    "populated_count": 0,
                    "rollback_op": "add_property",
                }
            )
            rollback_items.append({"change": change, "property_row": None, "check": rollback_check})
        elif change.change_type == "change_property_classification" and change.phase == "migrate":
            if property_row is None or not isinstance(change.impact, dict):
                raise HTTPException(409, "schema change property no longer matches main ontology")
            current_classification = change.impact.get("current_classification")
            target_classification = change.impact.get("target_classification")
            if (
                current_classification not in _ALLOWED_PROPERTY_CLASSIFICATIONS
                or target_classification not in _ALLOWED_PROPERTY_CLASSIFICATIONS
                or property_row.classification != target_classification
            ):
                raise HTTPException(409, "schema change property no longer matches main ontology")
            rollback_check.update(
                {
                    "property": _property_type_out(property_row),
                    "populated_count": None,
                    "rollback_op": "change_property_classification",
                    "restore_classification": current_classification,
                }
            )
            rollback_items.append({"change": change, "property_row": property_row, "check": rollback_check})
        else:
            raise HTTPException(409, "unsupported ontology schema change")

    rollback_checks: list[dict[str, Any]] = []
    rolled_back_changes: list[OntologySchemaChangeModel] = []
    for item in rollback_items:
        change = item["change"]
        rollback_check = item["check"]
        if rollback_check["rollback_op"] == "remove_property":
            db.delete(item["property_row"])
        elif rollback_check["rollback_op"] == "add_property":
            db.add(
                PropertyTypeModel(
                    object_type_key=change.target_type,
                    key=change.property_key,
                    **_property_fields_from_payload(rollback_check["property"]),
                )
            )
        else:
            item["property_row"].classification = rollback_check["restore_classification"]
        rollback_check["schema_ver_after"] = _bump_object_type_schema_ver(db, change.target_type)
        rollback_checks.append(rollback_check)
        rolled_back_changes.append(change)

    branch.status = "rolled_back"
    branch.updated_at = dt.datetime.now(dt.UTC)
    audit = write_audit(
        db,
        actor=actor.id,
        action_key="ontology.branch.rollback",
        purpose="ontology_schema_governance",
        decision={
            "allowed": True,
            "tenant_key": tenant_key,
            "package_name": package_name,
            "branch": branch.branch,
            "rolled_back_changes": len(rolled_back_changes),
        },
        edits=[
            {
                **_schema_change_audit_edit(change, rollback_check["rollback_op"]),
                "property": rollback_check["property"],
                "schema_ver_before": rollback_check["schema_ver_before"],
                "schema_ver_after": rollback_check["schema_ver_after"],
            }
            for change, rollback_check in zip(rolled_back_changes, rollback_checks, strict=True)
        ],
        simulation={
            "rollback_of_change_ids": [change.id for change in rolled_back_changes],
            "rollback_checks": rollback_checks,
        },
        status="rolled_back",
    )
    db.commit()
    return {
        "tenant_key": tenant_key,
        "package_name": package_name,
        "branch": branch.branch,
        "status": branch.status,
        "rolled_back_changes": len(rolled_back_changes),
        "rolled_back_change_ids": [change.id for change in rolled_back_changes],
        "audit_id": audit.id,
        "changes": [_schema_change_out(branch, change) for change in rolled_back_changes],
    }


@router.post("/platform/tenants/{tenant_key}/packages/{package_name}/branches/{branch_name}/abandon")
def abandon_ontology_branch(
    tenant_key: str,
    package_name: str,
    branch_name: str,
    db: DbSession,
    actor: CurrentActor,
) -> dict[str, Any]:
    _require_tenant_admin(tenant_key, actor)
    branch = _branch_or_404(db, tenant_key, package_name, branch_name, actor)
    if branch.status != "open":
        raise HTTPException(409, "only open ontology branches can be abandoned")
    changes = (
        db.execute(
            select(OntologySchemaChangeModel)
            .where(
                OntologySchemaChangeModel.branch_id == branch.id,
                OntologySchemaChangeModel.status == "proposed",
            )
            .order_by(OntologySchemaChangeModel.id)
        )
        .scalars()
        .all()
    )
    for change in changes:
        change.status = "rejected"
    branch.status = "abandoned"
    branch.updated_at = dt.datetime.now(dt.UTC)
    audit = write_audit(
        db,
        actor=actor.id,
        action_key="ontology.branch.abandon",
        purpose="ontology_schema_governance",
        decision={
            "allowed": True,
            "tenant_key": tenant_key,
            "package_name": package_name,
            "branch": branch.branch,
            "rejected_changes": len(changes),
        },
        edits=[_schema_change_audit_edit(change, "reject_schema_change") for change in changes],
        simulation={"abandoned_change_ids": [change.id for change in changes]},
        status="abandoned",
    )
    db.commit()
    return {
        "tenant_key": tenant_key,
        "package_name": package_name,
        "branch": branch.branch,
        "status": branch.status,
        "rejected_changes": len(changes),
        "audit_id": audit.id,
        "changes": [_schema_change_out(branch, change) for change in changes],
    }


@router.get("/platform/tenants/{tenant_key}/ontology/object-types")
def list_tenant_object_types(tenant_key: str, db: DbSession, actor: CurrentActor) -> dict[str, Any]:
    _tenant_or_404(db, tenant_key, actor)
    package_names = _installed_package_names(db, tenant_key)
    if not package_names:
        return {"tenant_key": tenant_key, "object_types": []}
    rows = (
        db.execute(
            select(ObjectTypeModel).where(ObjectTypeModel.package.in_(package_names)).order_by(ObjectTypeModel.key)
        )
        .scalars()
        .all()
    )
    return {
        "tenant_key": tenant_key,
        "object_types": [{"key": row.key, "displayName": row.display_name, "package": row.package} for row in rows],
    }


@router.get("/platform/tenants/{tenant_key}/ontology/action-types")
def list_tenant_action_types(tenant_key: str, db: DbSession, actor: CurrentActor) -> dict[str, Any]:
    _tenant_or_404(db, tenant_key, actor)
    package_names = _installed_package_names(db, tenant_key)
    if not package_names:
        return {"tenant_key": tenant_key, "action_types": []}
    rows = (
        db.execute(
            select(ActionTypeModel).where(ActionTypeModel.package.in_(package_names)).order_by(ActionTypeModel.key)
        )
        .scalars()
        .all()
    )
    return {
        "tenant_key": tenant_key,
        "action_types": [
            {"key": row.key, "displayName": row.display_name, "targetType": row.target_type, "package": row.package}
            for row in rows
        ],
    }


# ----------------------------------------------------------------- ontology
@router.get("/ontology/object-types")
def list_object_types(db: DbSession, actor: CurrentActor) -> list[dict]:
    package_names = policy.tenant_installed_package_names(db, actor)
    rows = (
        db.execute(
            select(ObjectTypeModel)
            .where(_package_visibility_clause(ObjectTypeModel.package, package_names))
            .order_by(ObjectTypeModel.key)
        )
        .scalars()
        .all()
    )
    return [{"key": r.key, "displayName": r.display_name, **r.definition} for r in rows]


@router.get("/ontology/object-types/{key}")
def get_object_type(key: str, db: DbSession, actor: CurrentActor) -> dict:
    r = db.get(ObjectTypeModel, key)
    if not r or not policy.tenant_can_use_package(db, actor, r.package):
        raise HTTPException(404, "object type not found")
    properties = (
        db.execute(
            select(PropertyTypeModel).where(PropertyTypeModel.object_type_key == key).order_by(PropertyTypeModel.key)
        )
        .scalars()
        .all()
    )
    return {
        "key": r.key,
        "displayName": r.display_name,
        **r.definition,
        "properties": [_property_type_out(row) for row in properties],
    }


@router.get("/ontology/action-types")
def list_action_types(db: DbSession, actor: CurrentActor) -> list[dict]:
    package_names = policy.tenant_installed_package_names(db, actor)
    rows = (
        db.execute(
            select(ActionTypeModel)
            .where(_package_visibility_clause(ActionTypeModel.package, package_names))
            .order_by(ActionTypeModel.key)
        )
        .scalars()
        .all()
    )
    return [{"key": r.key, "displayName": r.display_name, "targetType": r.target_type, **r.definition} for r in rows]


# ------------------------------------------------------------ entity resolution
def _visible_rids_query(db: Session, actor: Actor, object_type: str | None = None):
    visible_types = policy.tenant_visible_object_types(db, actor)
    if not visible_types:
        return None
    if object_type is not None:
        if object_type not in visible_types:
            return None
        predicate = policy.object_visibility_predicate(actor, object_type)
    else:
        predicate = policy.object_visibility_predicate(actor)
    visibility_clause = predicate.to_sqlalchemy(db.get_bind().dialect.name)
    if visibility_clause is False:
        return None
    visibility_filter: Any = visibility_clause
    query = select(ObjectModel.rid).where(ObjectModel.deleted.is_(False), visibility_filter)
    if object_type is not None:
        query = query.where(ObjectModel.type == object_type)
    else:
        query = query.where(ObjectModel.type.in_(visible_types))
    return query


def _visible_rid_set(db: Session, actor: Actor, rids: set[str]) -> set[str]:
    if not rids:
        return set()
    visible_query = _visible_rids_query(db, actor)
    if visible_query is None:
        return set()
    return set(
        db.execute(
            select(ObjectModel.rid).where(
                ObjectModel.rid.in_(sorted(rids)),
                ObjectModel.rid.in_(visible_query),
            )
        ).scalars()
    )


def _safe_er_candidate_evidence(db: Session, actor: Actor, evidence: dict[str, Any]) -> dict[str, Any]:
    target_rids = graph_target_rids(evidence)
    visible_targets = _visible_rid_set(db, actor, target_rids)
    return sanitize_candidate_evidence(evidence, visible_graph_targets=visible_targets)


def _er_candidate_out(db: Session, actor: Actor, candidate: EntityResolutionCandidateModel) -> dict[str, Any]:
    evidence = candidate.evidence if isinstance(candidate.evidence, dict) else {}
    return {
        "id": candidate.id,
        "object_type": candidate.object_type,
        "left_rid": candidate.left_rid,
        "right_rid": candidate.right_rid,
        "match_kind": candidate.match_kind,
        "relation": candidate.relation,
        "status": candidate.status,
        "confidence": candidate.confidence,
        "score_band": candidate.score_band,
        "features": candidate.features,
        "evidence": _safe_er_candidate_evidence(db, actor, evidence),
        "match_version": candidate.match_version,
        "created_at": candidate.created_at.isoformat(),
    }


@router.get("/entity-resolution/candidates")
def list_entity_resolution_candidates(
    db: DbSession,
    actor: CurrentActor,
    object_type: str | None = None,
    candidate_status: str = "pending",
    limit: int = 50,
) -> dict[str, Any]:
    if candidate_status not in {"pending", "accepted"}:
        raise HTTPException(400, "candidate_status must be pending or accepted")
    visible_query = _visible_rids_query(db, actor, object_type)
    if visible_query is None:
        return {"candidates": []}
    bounded_limit = min(max(limit, 1), 100)
    query = (
        select(EntityResolutionCandidateModel)
        .where(
            EntityResolutionCandidateModel.status == candidate_status,
            EntityResolutionCandidateModel.left_rid.in_(visible_query),
            EntityResolutionCandidateModel.right_rid.in_(visible_query),
        )
        .order_by(EntityResolutionCandidateModel.confidence.desc(), EntityResolutionCandidateModel.created_at.desc())
        .limit(bounded_limit)
    )
    if object_type is not None:
        query = query.where(EntityResolutionCandidateModel.object_type == object_type)
    rows = db.execute(query).scalars().all()
    return {"candidates": [_er_candidate_out(db, actor, row) for row in rows]}


# ----------------------------------------------------------------- Source Registry
SOURCE_REGISTER_ACTION = "source.register"
SOURCE_LAND_RAW_BATCH_ACTION = "source.land_raw_batch"
SourceKind = Literal["csv", "jdbc", "rest"]


class PullResult(Protocol):
    batch_key: str
    rows: list[dict[str, Any]]
    provenance: dict[str, Any]


def _is_admin(actor: Actor) -> bool:
    return "admin" in actor.roles


def _source_out(source: SourceRegistryModel) -> SourceOut:
    return SourceOut(
        key=source.key,
        kind=cast(SourceKind, source.kind),
        display_name=source.display_name,
        config=source.config,
        classification=source.classification,
        created_by=source.created_by,
        created_at=source.created_at,
    )


def _action_type_for_actor(db: Session, key: str, actor: Actor) -> ActionTypeModel:
    action = db.get(ActionTypeModel, key)
    if action is None or not policy.tenant_can_use_action_type(db, actor, action):
        raise HTTPException(404, "action type not found")
    return action


def _raw_batch_out(batch: RawBatchModel) -> RawBatchOut:
    return RawBatchOut(
        key=batch.key,
        source_key=batch.source_key,
        source_version=batch.source_version,
        status=batch.status,
        row_count=batch.row_count,
        provenance=batch.provenance,
        created_by=batch.created_by,
        created_at=batch.created_at,
    )


@router.get("/sources", response_model=list[SourceOut])
def list_sources(db: DbSession, actor: CurrentActor) -> list[SourceOut]:
    if not _is_admin(actor):
        raise HTTPException(403, "source registry requires admin role")
    rows = db.execute(select(SourceRegistryModel).order_by(SourceRegistryModel.key)).scalars().all()
    return [_source_out(row) for row in rows]


@router.post("/sources", response_model=SourceOut, status_code=status.HTTP_201_CREATED)
def create_source(req: SourceCreate, db: DbSession, actor: CurrentActor) -> SourceOut:
    if not _is_admin(actor):
        raise HTTPException(403, "source registry requires admin role")
    if db.get(SourceRegistryModel, req.key):
        raise HTTPException(409, "source already registered")

    action = _action_type_for_actor(db, SOURCE_REGISTER_ACTION, actor)

    result = action_runtime.invoke(
        db,
        action,
        actor,
        ActionInvoke(input=req.model_dump(), purpose=None, dry_run=False, approve=False),
    )
    if result.status == "denied":
        raise HTTPException(403, result.reason or "source registration denied")
    if result.status != "applied":
        raise HTTPException(409, result.reason or "source registration was not applied")

    source = db.get(SourceRegistryModel, req.key)
    if source is None:
        raise HTTPException(500, "source registration applied but source was not found")
    return _source_out(source)


@router.post("/sources/{source_key}/raw-batches", response_model=RawBatchOut, status_code=status.HTTP_201_CREATED)
def land_raw_batch(source_key: str, req: RawBatchCreate, db: DbSession, actor: CurrentActor) -> RawBatchOut:
    if not _is_admin(actor):
        raise HTTPException(403, "raw landing requires admin role")
    if db.get(SourceRegistryModel, source_key) is None:
        raise HTTPException(404, "source not found")
    if db.get(RawBatchModel, req.batch_key):
        raise HTTPException(409, "raw batch already landed")

    action = _action_type_for_actor(db, SOURCE_LAND_RAW_BATCH_ACTION, actor)

    action_input = req.model_dump()
    action_input["source_key"] = source_key
    result = action_runtime.invoke(
        db,
        action,
        actor,
        ActionInvoke(input=action_input, purpose=None, dry_run=False, approve=False),
    )
    if result.status == "denied":
        raise HTTPException(403, result.reason or "raw landing denied")
    if result.status != "applied":
        raise HTTPException(409, result.reason or "raw landing was not applied")

    batch = db.get(RawBatchModel, req.batch_key)
    if batch is None:
        raise HTTPException(500, "raw landing applied but batch was not found")
    return _raw_batch_out(batch)


@router.post("/sources/{source_key}/pull", response_model=RawBatchOut, status_code=status.HTTP_201_CREATED)
def pull_source(source_key: str, db: DbSession, actor: CurrentActor, response: Response) -> RawBatchOut:
    if not _is_admin(actor):
        raise HTTPException(403, "source pull requires admin role")
    source = db.get(SourceRegistryModel, source_key)
    if source is None:
        raise HTTPException(404, "source not found")

    try:
        pulled: PullResult
        if source.kind == "csv":
            pulled = pull_csv_source(source.key, source.config)
        elif source.kind == "rest":
            pulled = pull_rest_source(source.key, source.config)
        elif source.kind == "jdbc":
            pulled = pull_jdbc_source(source.key, source.config)
        else:
            raise HTTPException(409, "only csv, rest, and jdbc sources can be pulled in this phase")
    except NotImplementedError as exc:
        raise HTTPException(501, str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, f"csv source file not found: {exc}") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc

    existing = db.get(RawBatchModel, pulled.batch_key)
    if existing is not None:
        response.status_code = status.HTTP_200_OK
        return _raw_batch_out(existing)

    action = _action_type_for_actor(db, SOURCE_LAND_RAW_BATCH_ACTION, actor)

    result = action_runtime.invoke(
        db,
        action,
        actor,
        ActionInvoke(
            input={
                "source_key": source.key,
                "batch_key": pulled.batch_key,
                "rows": pulled.rows,
                "provenance": pulled.provenance,
                "status": "landed",
            },
            purpose=None,
            dry_run=False,
            approve=False,
        ),
    )
    if result.status == "denied":
        raise HTTPException(403, result.reason or "source pull denied")
    if result.status != "applied":
        raise HTTPException(409, result.reason or "source pull was not applied")

    batch = db.get(RawBatchModel, pulled.batch_key)
    if batch is None:
        raise HTTPException(500, "source pull applied but batch was not found")
    return _raw_batch_out(batch)


# ----------------------------------------------------------------- ObjectSet
@router.post("/objectsets/query", response_model=ObjectSetResult)
def query_objectset(q: ObjectSetQuery, db: DbSession, actor: CurrentActor) -> ObjectSetResult:
    return objectset.evaluate(db, q.base_type, q.pipeline, actor, q.limit)


# ----------------------------------------------------------------- AI tools
def _agent_tool_out(binding: AgentToolBindingModel, action: ActionTypeModel | None = None) -> AgentToolOut:
    input_schema = binding.input_schema
    if action is not None and not input_schema:
        input_schema = action.definition.get("input", {})
    return AgentToolOut(
        key=binding.bound_to,
        binding_type=cast(Literal["action", "function"], binding.binding_type),
        bound_to=binding.bound_to,
        display_name=binding.display_name,
        description_for_llm=binding.description_for_llm,
        input_schema=input_schema,
        autonomy_tier=cast(Literal["T0", "T1", "T2", "T3"], binding.autonomy_tier),
        risk_tier=cast(Literal["low", "medium", "high", "critical"], binding.risk_tier),
    )


@router.get("/ai/tools", response_model=AgentToolListOut)
def list_agent_tools(db: DbSession, actor: CurrentActor) -> AgentToolListOut:
    bindings = (
        db.execute(
            select(AgentToolBindingModel)
            .where(AgentToolBindingModel.enabled.is_(True))
            .order_by(AgentToolBindingModel.key)
        )
        .scalars()
        .all()
    )
    tools: list[AgentToolOut] = []
    for binding in bindings:
        if binding.binding_type == "action":
            action = db.get(ActionTypeModel, binding.bound_to)
            if (
                action is None
                or not policy.tenant_can_use_action_type(db, actor, action)
                or not policy.can_perform_action(actor, action.key)
            ):
                continue
            tools.append(_agent_tool_out(binding, action))
        elif binding.binding_type == "function" and policy.can_use_agent_function(actor, binding.bound_to):
            tools.append(_agent_tool_out(binding))
    return AgentToolListOut(tools=tools)


@router.post("/ai/rag/search", response_model=OntologyRagSearchOut)
def search_ontology_rag(req: OntologyRagSearch, db: DbSession, actor: CurrentActor) -> OntologyRagSearchOut:
    contexts = search_contexts(db, actor, req.query, req.base_type, req.pipeline, req.limit)
    context_rids = [str(context["rid"]) for context in contexts]
    audit_rag_search(
        db,
        actor,
        query=req.query,
        base_type=req.base_type,
        pipeline=req.pipeline,
        context_rids=context_rids,
    )
    db.commit()
    return OntologyRagSearchOut(contexts=[OntologyRagContextOut(**context) for context in contexts])


@router.post("/ai/agent/invoke", response_model=AgentInvokeOut)
def invoke_ai_agent(req: AgentInvokeRequest, db: DbSession, actor: CurrentActor) -> AgentInvokeOut:
    return invoke_agent(db, actor, req)


def _effective_autonomy_eval_thresholds(payload: AgentAutonomyEvalGateCreate) -> dict[str, float]:
    unknown = sorted(set(payload.thresholds) - set(AUTONOMY_EVAL_REQUIRED_THRESHOLDS))
    if unknown:
        raise HTTPException(422, f"unknown autonomy eval threshold: {', '.join(unknown)}")
    return {
        key: max(minimum, payload.thresholds.get(key, minimum))
        for key, minimum in AUTONOMY_EVAL_REQUIRED_THRESHOLDS.items()
    }


def _metric_threshold_results(metrics: dict[str, float], thresholds: dict[str, float]) -> dict[str, Any]:
    results: dict[str, Any] = {}
    missing_metrics: list[str] = []
    failed_metrics: dict[str, dict[str, float]] = {}
    for key, threshold in thresholds.items():
        metric = metrics.get(key)
        if metric is None:
            missing_metrics.append(key)
            results[key] = {"threshold": threshold, "passed": False}
            continue
        passed = metric >= threshold
        results[key] = {"metric": metric, "threshold": threshold, "passed": passed}
        if not passed:
            failed_metrics[key] = {"metric": metric, "threshold": threshold}
    return {
        "thresholds_met": not missing_metrics and not failed_metrics,
        "missing_metrics": missing_metrics,
        "failed_metrics": failed_metrics,
        "results": results,
    }


def _utc(value: dt.datetime) -> dt.datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=dt.UTC)
    return value.astimezone(dt.UTC)


def _eval_report_evidence_for_gate(
    db: Session,
    *,
    tenant_key: str,
    payload: AgentAutonomyEvalGateCreate,
    gate_status: str,
    required_metric_keys: set[str],
) -> dict[str, Any]:
    raw_report_id = payload.evidence.get("eval_report_id")
    raw_report_hash = payload.evidence.get("eval_report_hash")
    if not isinstance(raw_report_id, int | str):
        raise HTTPException(422, "eval report evidence must include eval_report_id")
    try:
        report_id = int(raw_report_id)
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, "eval report evidence must include eval_report_id") from exc
    if report_id <= 0:
        raise HTTPException(422, "eval report evidence must include eval_report_id")
    if not isinstance(raw_report_hash, str) or len(raw_report_hash) != 64:
        raise HTTPException(422, "eval report evidence must include eval_report_hash")

    report = db.get(AgentEvalReportModel, report_id)
    if report is None or report.tenant_key != tenant_key:
        raise HTTPException(422, "eval report evidence not found")
    if report.report_hash != raw_report_hash:
        raise HTTPException(422, "eval report hash mismatch")
    if _utc(report.expires_at) <= dt.datetime.now(dt.UTC):
        raise HTTPException(422, "stale eval report")
    if gate_status == "passed" and report.status != "passed":
        raise HTTPException(422, "passing eval gate requires a passed eval report")

    missing_report_metrics = sorted(key for key in required_metric_keys if key not in report.metrics)
    if missing_report_metrics:
        raise HTTPException(422, f"eval report missing metrics: {', '.join(missing_report_metrics)}")
    metric_mismatches: dict[str, dict[str, float]] = {}
    for key in sorted(required_metric_keys):
        submitted = payload.metrics.get(key)
        if submitted is None:
            continue
        report_metric = float(report.metrics[key])
        if not math.isclose(submitted, report_metric, rel_tol=0.0, abs_tol=1e-12):
            metric_mismatches[key] = {"submitted": submitted, "report": report_metric}
    if metric_mismatches:
        raise HTTPException(422, "eval report metrics do not match submitted gate metrics")

    return {
        "eval_report_id": report.id,
        "eval_report_hash": report.report_hash,
        "eval_report_status": report.status,
        "eval_report_evidence_hash": report.evidence_hash,
    }


def _agent_autonomy_eval_gate_out(gate: AgentAutonomyEvalGateModel) -> AgentAutonomyEvalGateOut:
    return AgentAutonomyEvalGateOut(
        id=gate.id,
        tenant_key=gate.tenant_key,
        autonomy_tier=cast(Literal["T2", "T3"], gate.autonomy_tier),
        scope=gate.scope,
        status=cast(Literal["passed", "failed", "revoked"], gate.status),
        thresholds={str(key): float(value) for key, value in gate.thresholds.items()},
        metrics={str(key): float(value) for key, value in gate.metrics.items()},
        evidence_hash=gate.evidence_hash,
        recorded_by=gate.recorded_by,
        audit_id=gate.audit_id,
        created_at=gate.created_at,
        expires_at=gate.expires_at,
    )


@router.post(
    "/platform/tenants/{tenant_key}/ai/autonomy/eval-gates",
    response_model=AgentAutonomyEvalGateOut,
    status_code=status.HTTP_201_CREATED,
)
def record_agent_autonomy_eval_gate(
    tenant_key: str,
    payload: AgentAutonomyEvalGateCreate,
    db: DbSession,
    actor: CurrentActor,
) -> AgentAutonomyEvalGateOut:
    _tenant_or_404(db, tenant_key, actor)
    if not policy.can_perform_action(actor, AUTONOMY_EVAL_GATE_RECORD_ACTION):
        raise HTTPException(403, "autonomy eval gate recording requires action grant")
    policy.install_database_policy_context(db, actor)

    effective_thresholds = _effective_autonomy_eval_thresholds(payload)
    threshold_results = _metric_threshold_results(payload.metrics, effective_thresholds)
    gate_status = "passed" if threshold_results["thresholds_met"] else "failed"
    eval_report_evidence = _eval_report_evidence_for_gate(
        db,
        tenant_key=tenant_key,
        payload=payload,
        gate_status=gate_status,
        required_metric_keys=set(effective_thresholds),
    )
    gate_summary: dict[str, Any] = {
        "tenant_key": tenant_key,
        "autonomy_tier": payload.autonomy_tier,
        "scope": payload.scope,
        "status": gate_status,
        "thresholds": effective_thresholds,
        "submitted_thresholds": payload.thresholds,
        "metrics": payload.metrics,
        "threshold_results": threshold_results,
        **eval_report_evidence,
        "expires_at": payload.expires_at.isoformat(),
    }
    evidence_hash = _stable_hash({**gate_summary, "evidence": payload.evidence})
    gate_summary["evidence_hash"] = evidence_hash
    audit = write_audit(
        db,
        actor=actor.id,
        action_key=AUTONOMY_EVAL_GATE_RECORD_ACTION,
        purpose="ai_autonomy_eval_gate",
        decision={
            "allowed": True,
            "tenant_key": tenant_key,
            "autonomy_tier": payload.autonomy_tier,
            "scope": payload.scope,
            "status": gate_status,
            "thresholds_met": threshold_results["thresholds_met"],
            "missing_metrics": threshold_results["missing_metrics"],
            "failed_metrics": threshold_results["failed_metrics"],
            "eval_report_id": eval_report_evidence["eval_report_id"],
            "eval_report_hash": eval_report_evidence["eval_report_hash"],
        },
        edits=[
            {
                "op": "record_agent_autonomy_eval_gate",
                "tenant_key": tenant_key,
                "autonomy_tier": payload.autonomy_tier,
                "scope": payload.scope,
                "status": gate_status,
            }
        ],
        simulation={"gate": gate_summary},
        status="recorded",
    )
    gate = AgentAutonomyEvalGateModel(
        tenant_key=tenant_key,
        autonomy_tier=payload.autonomy_tier,
        scope=payload.scope,
        status=gate_status,
        thresholds=effective_thresholds,
        metrics=payload.metrics,
        evidence=payload.evidence,
        evidence_hash=evidence_hash,
        recorded_by=actor.id,
        audit_id=audit.id,
        expires_at=payload.expires_at,
    )
    db.add(gate)
    db.commit()
    db.refresh(gate)
    return _agent_autonomy_eval_gate_out(gate)


# ----------------------------------------------------------------- single object
def _visible_object_model(db: Session, rid: str, actor: Actor, unauthorized_status: int = 403) -> ObjectModel:
    policy.install_database_policy_context(db, actor)
    visible_types = policy.tenant_visible_object_types(db, actor)
    if not visible_types:
        raise HTTPException(404, "object not found")
    if unauthorized_status != 404:
        tenant_scoped_rid = db.execute(
            select(ObjectModel.rid)
            .where(
                ObjectModel.rid == rid,
                ObjectModel.tenant_key == actor.tenant_id,
                ObjectModel.type.in_(visible_types),
                ObjectModel.deleted.is_(False),
            )
            .limit(1)
        ).scalar_one_or_none()
        if tenant_scoped_rid is None:
            raise HTTPException(404, "object not found")

    visibility_clause = policy.object_visibility_predicate(actor).to_sqlalchemy(db.get_bind().dialect.name)
    if visibility_clause is False:
        raise HTTPException(unauthorized_status, "not authorized for this object")
    visibility_filter: Any = visibility_clause
    obj = db.execute(
        select(ObjectModel)
        .where(
            ObjectModel.rid == rid,
            ObjectModel.type.in_(visible_types),
            ObjectModel.deleted.is_(False),
            visibility_filter,
        )
        .limit(1)
    ).scalar_one_or_none()
    if obj is None:
        raise HTTPException(unauthorized_status, "not authorized for this object")
    return obj


def _object_out_from_model(db: Session, obj: ObjectModel, actor: Actor) -> ObjectOut:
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


@router.get("/objects/{rid}", response_model=ObjectOut)
def get_object(rid: str, db: DbSession, actor: CurrentActor) -> ObjectOut:
    return _object_out_from_model(db, _visible_object_model(db, rid, actor), actor)


def _visible_workbench_object(db: Session, rid: str, actor: Actor) -> ObjectOut:
    return _object_out_from_model(db, _visible_object_model(db, rid, actor, unauthorized_status=404), actor)


def _visible_object_or_none(db: Session, rid: str, actor: Actor) -> ObjectOut | None:
    try:
        return _visible_workbench_object(db, rid, actor)
    except HTTPException as exc:
        if exc.status_code == 404:
            return None
        raise


def _visible_workbench_links(
    db: Session,
    rid: str,
    actor: Actor,
    direction: Literal["outgoing", "incoming"],
) -> list[WorkbenchGraphLink]:
    visibility_clause = policy.object_visibility_predicate(actor).to_sqlalchemy(db.get_bind().dialect.name)
    if visibility_clause is False:
        return []
    visible_types = policy.tenant_visible_object_types(db, actor)
    if not visible_types:
        return []
    visibility_filter: Any = visibility_clause
    root_clause = (
        GraphLinkProjectionModel.from_rid == rid if direction == "outgoing" else GraphLinkProjectionModel.to_rid == rid
    )
    related_join = (
        ObjectModel.rid == GraphLinkProjectionModel.to_rid
        if direction == "outgoing"
        else ObjectModel.rid == GraphLinkProjectionModel.from_rid
    )
    rows = (
        db.execute(
            select(
                GraphLinkProjectionModel.from_rid,
                GraphLinkProjectionModel.link_type,
                GraphLinkProjectionModel.to_rid,
            )
            .join(ObjectModel, related_join)
            .where(
                root_clause,
                GraphLinkProjectionModel.tenant_key == actor.tenant_id,
                GraphLinkProjectionModel.deleted.is_(False),
                ObjectModel.deleted.is_(False),
                ObjectModel.type.in_(visible_types),
                visibility_filter,
            )
            .order_by(GraphLinkProjectionModel.id)
        )
        .mappings()
        .all()
    )
    return [
        WorkbenchGraphLink(
            from_rid=str(row["from_rid"]),
            link_type=str(row["link_type"]),
            to_rid=str(row["to_rid"]),
        )
        for row in rows
    ]


def _visible_workbench_relationships(db: Session, rid: str, actor: Actor) -> dict[str, dict[str, list[dict[str, Any]]]]:
    relationships: dict[str, dict[str, list[dict[str, Any]]]] = {"outgoing": {}, "incoming": {}}
    outgoing = _visible_workbench_links(db, rid, actor, "outgoing")
    incoming = _visible_workbench_links(db, rid, actor, "incoming")
    for link in outgoing:
        related = _visible_object_or_none(db, link.to_rid, actor)
        if related is not None:
            relationships["outgoing"].setdefault(link.link_type, []).append(related.model_dump())
    for link in incoming:
        related = _visible_object_or_none(db, link.from_rid, actor)
        if related is not None:
            relationships["incoming"].setdefault(link.link_type, []).append(related.model_dump())
    return relationships


def _workbench_actions(db: Session, object_type: str, actor: Actor) -> list[dict[str, Any]]:
    actions = db.execute(
        select(ActionTypeModel).where(ActionTypeModel.target_type == object_type).order_by(ActionTypeModel.key)
    ).scalars()
    bindings = {
        binding.bound_to: binding
        for binding in db.execute(
            select(AgentToolBindingModel).where(
                AgentToolBindingModel.binding_type == "action",
                AgentToolBindingModel.enabled.is_(True),
            )
        )
        .scalars()
        .all()
    }
    visible_actions: list[dict[str, Any]] = []
    for action in actions:
        if not policy.tenant_can_use_action_type(db, actor, action):
            continue
        if action.definition.get("platform_action") is True:
            continue
        if not policy.can_perform_action(actor, action.key):
            continue
        binding = bindings.get(action.key)
        visible_actions.append(
            {
                "key": action.key,
                "display_name": action.display_name,
                "target_type": action.target_type,
                "input": action.definition.get("input", {}),
                "approval_when_classification_in": action.definition.get("approval_when_classification_in", []),
                "agent_tool": None
                if binding is None
                else {
                    "key": binding.key,
                    "autonomy_tier": binding.autonomy_tier,
                    "risk_tier": binding.risk_tier,
                },
            }
        )
    return visible_actions


def _workbench_recent_activity(db: Session, rid: str, actor: Actor, limit: int = 20) -> list[dict[str, Any]]:
    rows = (
        db.execute(
            select(EditLogModel).where(EditLogModel.target_rid == rid).order_by(EditLogModel.id.desc()).limit(limit)
        )
        .scalars()
        .all()
    )
    return [
        {
            "id": row.id,
            "ts": row.ts.isoformat(),
            "op": row.op,
            "target": _sanitize_rids_for_actor(db, actor, row.target_rid),
            "actor": row.actor,
            "action": row.action_key,
            "payload": _sanitize_edit_payload_for_actor(db, actor, row.target_rid, row.payload),
        }
        for row in rows
    ]


def _workbench_available_types(db: Session, actor: Actor) -> list[dict[str, str]]:
    rows = db.execute(select(ObjectTypeModel).order_by(ObjectTypeModel.key)).scalars().all()
    return [
        {"key": row.key, "display_name": row.display_name}
        for row in rows
        if policy.tenant_can_use_package(db, actor, row.package)
        and policy.object_visibility_predicate(actor, row.key).allowed
    ]


@router.get("/workbench/objects")
def list_workbench_objects(
    object_type: str,
    db: DbSession,
    actor: CurrentActor,
    search: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    pipeline: list[ObjectSetOp] = []
    if search:
        pipeline.append(ObjectSetOp(op="search", args={"query": search}))
    result = objectset.evaluate(db, object_type, pipeline, actor, max(1, min(limit, 100)))
    return {
        "object_type": object_type,
        "objects": [obj.model_dump() for obj in result.objects],
        "total": result.total,
        "redactions": result.redactions,
        "available_types": _workbench_available_types(db, actor),
    }


def _workbench_object_label(obj: ObjectOut) -> str:
    label = obj.properties.get("name") or obj.properties.get("email")
    if label is None:
        label = next(iter(obj.primary_key.values()), obj.rid)
    return str(label)


def _workbench_graph_node(obj: ObjectOut) -> dict[str, Any]:
    return {
        "data": {
            "id": obj.rid,
            "rid": obj.rid,
            "type": obj.type,
            "label": _workbench_object_label(obj),
            "object": obj.model_dump(),
        }
    }


@router.get("/workbench/objects/{rid}/graph")
def get_workbench_object_graph(rid: str, db: DbSession, actor: CurrentActor) -> dict[str, Any]:
    root = _visible_workbench_object(db, rid, actor)
    nodes: dict[str, dict[str, Any]] = {root.rid: _workbench_graph_node(root)}
    edges: list[dict[str, Any]] = []
    links = _visible_workbench_links(db, rid, actor, "outgoing") + _visible_workbench_links(db, rid, actor, "incoming")
    for link in links:
        related_rid = link.to_rid if link.from_rid == rid else link.from_rid
        related = _visible_object_or_none(db, related_rid, actor)
        if related is None:
            continue
        nodes.setdefault(related.rid, _workbench_graph_node(related))
        edges.append(
            {
                "data": {
                    "id": f"{link.link_type}:{link.from_rid}:{link.to_rid}",
                    "source": link.from_rid,
                    "target": link.to_rid,
                    "link_type": link.link_type,
                }
            }
        )
    return {"root": root.rid, "nodes": list(nodes.values()), "edges": edges}


@router.get("/workbench/objects/{rid}")
def get_workbench_object_page(rid: str, db: DbSession, actor: CurrentActor) -> dict[str, Any]:
    obj = _visible_workbench_object(db, rid, actor)
    return {
        "object": obj.model_dump(),
        "relationships": _visible_workbench_relationships(db, rid, actor),
        "actions": _workbench_actions(db, obj.type, actor),
        "recent_activity": _workbench_recent_activity(db, rid, actor),
    }


def _workbench_objectset_accessible(row: WorkbenchObjectSetModel, actor: Actor) -> bool:
    return row.owner == actor.id or actor.id in [str(item) for item in (row.shared_with or [])]


def _workbench_objectset_owned_by_actor(db: Session, key: str, actor: Actor) -> WorkbenchObjectSetModel | None:
    return db.execute(
        select(WorkbenchObjectSetModel)
        .where(WorkbenchObjectSetModel.owner == actor.id, WorkbenchObjectSetModel.key == key)
        .limit(1)
    ).scalar_one_or_none()


def _workbench_objectset_out(db: Session, row: WorkbenchObjectSetModel, actor: Actor) -> WorkbenchObjectSetOut:
    pipeline = [ObjectSetOp.model_validate(step) for step in row.pipeline]
    result = objectset.evaluate(db, row.base_type, pipeline, actor, limit=100)
    return WorkbenchObjectSetOut(
        key=row.key,
        display_name=row.display_name,
        owner=row.owner,
        base_type=row.base_type,
        pipeline=pipeline,
        shared_with=[str(item) for item in (row.shared_with or [])],
        created_at=row.created_at,
        updated_at=row.updated_at,
        result=result,
    )


def _workbench_objectset_or_404(db: Session, key: str, actor: Actor) -> WorkbenchObjectSetModel:
    owned = _workbench_objectset_owned_by_actor(db, key, actor)
    if owned is not None:
        return owned
    rows = db.execute(select(WorkbenchObjectSetModel).where(WorkbenchObjectSetModel.key == key)).scalars().all()
    for row in rows:
        if actor.id in [str(item) for item in (row.shared_with or [])]:
            return row
    raise HTTPException(404, "workbench objectset not found")


@router.post(
    "/workbench/objectsets",
    response_model=WorkbenchObjectSetOut,
    status_code=status.HTTP_201_CREATED,
)
def create_workbench_objectset(
    req: WorkbenchObjectSetCreate,
    db: DbSession,
    actor: CurrentActor,
) -> WorkbenchObjectSetOut:
    if _workbench_objectset_owned_by_actor(db, req.key, actor) is not None:
        raise HTTPException(409, "workbench objectset already exists")
    if db.get(ObjectTypeModel, req.base_type) is None:
        raise HTTPException(404, "object type not found")
    row = WorkbenchObjectSetModel(
        key=req.key,
        display_name=req.display_name,
        owner=actor.id,
        base_type=req.base_type,
        pipeline=[step.model_dump() for step in req.pipeline],
        shared_with=[],
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return _workbench_objectset_out(db, row, actor)


@router.get("/workbench/objectsets", response_model=WorkbenchObjectSetListOut)
def list_workbench_objectsets(db: DbSession, actor: CurrentActor) -> WorkbenchObjectSetListOut:
    rows = (
        db.execute(
            select(WorkbenchObjectSetModel).order_by(WorkbenchObjectSetModel.created_at, WorkbenchObjectSetModel.key)
        )
        .scalars()
        .all()
    )
    visible = [row for row in rows if _workbench_objectset_accessible(row, actor)]
    return WorkbenchObjectSetListOut(objectsets=[_workbench_objectset_out(db, row, actor) for row in visible])


@router.get("/workbench/objectsets/{key}", response_model=WorkbenchObjectSetOut)
def get_workbench_objectset(key: str, db: DbSession, actor: CurrentActor) -> WorkbenchObjectSetOut:
    row = _workbench_objectset_or_404(db, key, actor)
    return _workbench_objectset_out(db, row, actor)


@router.post("/workbench/objectsets/{key}/share", response_model=WorkbenchObjectSetOut)
def share_workbench_objectset(
    key: str,
    req: WorkbenchObjectSetShare,
    db: DbSession,
    actor: CurrentActor,
) -> WorkbenchObjectSetOut:
    row = _workbench_objectset_owned_by_actor(db, key, actor)
    if row is None:
        raise HTTPException(404, "workbench objectset not found")
    row.shared_with = sorted({str(item) for item in req.shared_with if str(item) and str(item) != row.owner})
    row.updated_at = dt.datetime.now(dt.UTC)
    db.commit()
    db.refresh(row)
    return _workbench_objectset_out(db, row, actor)


_RID_INPUT_BY_TARGET_TYPE = {
    "Person": "person_rid",
    "Asset": "asset_rid",
    "RiskFinding": "finding_rid",
}


@router.post("/workbench/objectsets/{key}/batch-actions/{action_key}/preview")
def preview_workbench_objectset_batch_action(
    key: str,
    action_key: str,
    req: WorkbenchBatchActionPreview,
    db: DbSession,
    actor: CurrentActor,
) -> dict[str, Any]:
    row = _workbench_objectset_or_404(db, key, actor)
    action = _action_type_for_actor(db, action_key, actor)
    if action.target_type != row.base_type:
        raise HTTPException(400, "action target type does not match workbench objectset")
    if not policy.can_perform_action(actor, action.key):
        raise HTTPException(403, "actor lacks permission for this action")
    rid_input = _RID_INPUT_BY_TARGET_TYPE.get(action.target_type, f"{action.target_type.lower()}_rid")
    pipeline = [ObjectSetOp.model_validate(step) for step in row.pipeline]
    scoped = objectset.evaluate(db, row.base_type, pipeline, actor, limit=req.limit)
    results: list[dict[str, Any]] = []
    for obj in scoped.objects:
        action_input = dict(req.input_overrides)
        action_input[rid_input] = obj.rid
        preview = action_runtime.invoke(
            db,
            action,
            actor,
            ActionInvoke(input=action_input, purpose=req.purpose, dry_run=True, approve=False),
        )
        results.append({"rid": obj.rid, "action": preview.model_dump()})
    return {
        "objectset_key": row.key,
        "action_key": action.key,
        "count": len(results),
        "results": results,
    }


def _safe_alert_payload(alert: AlertEventModel) -> dict[str, str]:
    return {"object_rid": alert.object_rid, "object_type": alert.object_type}


def _visible_alert_query(db: Session, actor: Actor):
    visibility_clause = policy.object_visibility_predicate(actor).to_sqlalchemy(db.get_bind().dialect.name)
    if visibility_clause is False:
        return None
    visibility_filter: Any = visibility_clause
    return (
        select(AlertEventModel)
        .join(ObjectSetSubscriptionModel, ObjectSetSubscriptionModel.key == AlertEventModel.subscription_key)
        .join(ObjectModel, ObjectModel.rid == AlertEventModel.object_rid)
        .where(
            ObjectSetSubscriptionModel.owner == actor.id,
            ObjectModel.deleted.is_(False),
            visibility_filter,
        )
    )


def _visible_alert_with_object_or_404(
    db: Session,
    alert_id: int,
    actor: Actor,
) -> tuple[AlertEventModel, ObjectOut]:
    query = _visible_alert_query(db, actor)
    if query is None:
        raise HTTPException(404, "alert not found")
    alert = db.execute(query.where(AlertEventModel.id == alert_id).limit(1)).scalar_one_or_none()
    if alert is None:
        raise HTTPException(404, "alert not found")
    obj = _visible_object_or_none(db, alert.object_rid, actor)
    if obj is None:
        raise HTTPException(404, "alert not found")
    return alert, obj


def _workbench_alert_out(db: Session, alert: AlertEventModel, obj: ObjectOut) -> dict[str, Any]:
    return {
        "id": alert.id,
        "subscription_key": alert.subscription_key,
        "object_rid": alert.object_rid,
        "object_type": alert.object_type,
        "status": alert.status,
        "payload": _safe_alert_payload(alert),
        "created_at": alert.created_at.isoformat(),
        "object": obj.model_dump(),
    }


@router.get("/workbench/alerts")
def list_workbench_alerts(
    db: DbSession,
    actor: CurrentActor,
    status_filter: str = "queued",
    limit: int = 50,
) -> dict[str, Any]:
    query = _visible_alert_query(db, actor)
    if query is None:
        return {"alerts": []}
    rows = (
        db.execute(
            query.where(AlertEventModel.status == status_filter)
            .order_by(AlertEventModel.created_at.desc(), AlertEventModel.id.desc())
            .limit(max(1, min(limit, 100)))
        )
        .scalars()
        .all()
    )
    alerts: list[dict[str, Any]] = []
    for alert in rows:
        obj = _visible_object_or_none(db, alert.object_rid, actor)
        if obj is not None:
            alerts.append(_workbench_alert_out(db, alert, obj))
    return {"alerts": alerts}


@router.post("/workbench/alerts/{alert_id}/triage")
def triage_workbench_alert(alert_id: int, db: DbSession, actor: CurrentActor) -> dict[str, Any]:
    alert, _ = _visible_alert_with_object_or_404(db, alert_id, actor)
    alert.status = "triaged"
    db.commit()
    db.refresh(alert)
    return {"id": alert.id, "status": alert.status}


def _workbench_comment_out(comment: WorkbenchCommentModel) -> dict[str, Any]:
    return {
        "id": comment.id,
        "author": comment.author,
        "body": comment.body,
        "alert_id": comment.alert_id,
    }


@router.post("/workbench/alerts/{alert_id}/comments", status_code=status.HTTP_201_CREATED)
def create_workbench_alert_comment(
    alert_id: int,
    req: WorkbenchCommentCreate,
    db: DbSession,
    actor: CurrentActor,
) -> dict[str, Any]:
    alert, _ = _visible_alert_with_object_or_404(db, alert_id, actor)
    comment = WorkbenchCommentModel(alert_id=alert.id, author=actor.id, body=req.body)
    db.add(comment)
    db.commit()
    db.refresh(comment)
    return _workbench_comment_out(comment)


@router.get("/workbench/alerts/{alert_id}/comments")
def list_workbench_alert_comments(alert_id: int, db: DbSession, actor: CurrentActor) -> dict[str, Any]:
    alert, _ = _visible_alert_with_object_or_404(db, alert_id, actor)
    return {"comments": _workbench_alert_comments(db, alert)}


def _workbench_alert_comments(db: Session, alert: AlertEventModel) -> list[dict[str, Any]]:
    rows = (
        db.execute(
            select(WorkbenchCommentModel)
            .where(WorkbenchCommentModel.alert_id == alert.id)
            .order_by(WorkbenchCommentModel.created_at, WorkbenchCommentModel.id)
        )
        .scalars()
        .all()
    )
    return [_workbench_comment_out(row) for row in rows]


@router.get("/workbench/alerts/{alert_id}/report")
def export_workbench_alert_report(alert_id: int, db: DbSession, actor: CurrentActor) -> dict[str, Any]:
    alert, obj = _visible_alert_with_object_or_404(db, alert_id, actor)
    return {
        "alert": _workbench_alert_out(db, alert, obj),
        "object": obj.model_dump(),
        "comments": _workbench_alert_comments(db, alert),
    }


@router.post("/workbench/action-console/alerts/{alert_id}/actions/{action_key}/preview")
def preview_action_console_alert_action(
    alert_id: int,
    action_key: str,
    req: WorkbenchActionConsolePreview,
    db: DbSession,
    actor: CurrentActor,
) -> dict[str, Any]:
    alert, obj = _visible_alert_with_object_or_404(db, alert_id, actor)
    action = _action_type_for_actor(db, action_key, actor)
    if action.target_type != obj.type:
        raise HTTPException(400, "action target type does not match alert object")
    if not policy.can_perform_action(actor, action.key):
        raise HTTPException(403, "actor lacks permission for this action")
    rid_input = _RID_INPUT_BY_TARGET_TYPE.get(action.target_type, f"{action.target_type.lower()}_rid")
    action_input = dict(req.input_overrides)
    action_input[rid_input] = obj.rid
    preview = action_runtime.invoke(
        db,
        action,
        actor,
        ActionInvoke(input=action_input, purpose=req.purpose, dry_run=True, approve=False),
    )
    return {
        "alert": _workbench_alert_out(db, alert, obj),
        "object": obj.model_dump(),
        "action": preview.model_dump(),
    }


@router.post("/workbench/action-console/alerts/{alert_id}/copilot")
def invoke_action_console_alert_copilot(
    alert_id: int,
    req: WorkbenchActionConsoleCopilot,
    db: DbSession,
    actor: CurrentActor,
) -> dict[str, Any]:
    alert, obj = _visible_alert_with_object_or_404(db, alert_id, actor)
    action_input = dict(req.input_overrides)
    if req.action_key is not None:
        action = _action_type_for_actor(db, req.action_key, actor)
        if action.target_type != obj.type:
            raise HTTPException(400, "action target type does not match alert object")
        rid_input = _RID_INPUT_BY_TARGET_TYPE.get(action.target_type, f"{action.target_type.lower()}_rid")
        action_input[rid_input] = obj.rid
    agent_result = invoke_agent(
        db,
        actor,
        AgentInvokeRequest(
            task=req.task,
            autonomy_tier=req.autonomy_tier,
            base_type=obj.type,
            limit=req.limit,
            action_key=req.action_key,
            action_input=action_input,
            purpose=req.purpose,
        ),
    )
    return {
        "alert": _workbench_alert_out(db, alert, obj),
        "object": obj.model_dump(),
        "agent": agent_result.model_dump(by_alias=True),
    }


@router.get("/objects/{rid}/properties/{property_key}/provenance", response_model=PropertyProvenanceOut)
def get_property_provenance(
    rid: str,
    property_key: str,
    db: DbSession,
    actor: CurrentActor,
) -> PropertyProvenanceOut:
    obj = _visible_object_model(db, rid, actor)
    mat = _materialize(db, obj)
    prop_classes = _property_classifications(db, obj.type)
    prop_classes.update(mat["security"].get("derived_classifications", {}))
    derived_markings = mat["security"].get("derived_markings", {})
    derived_marking = derived_markings.get(property_key) if isinstance(derived_markings, dict) else None
    if isinstance(derived_marking, dict):
        raw_compartments = derived_marking.get("compartments", [])
        compartments = [str(item) for item in raw_compartments] if isinstance(raw_compartments, list) else []
        can_read_property = policy.can_read_marking(
            actor,
            str(derived_marking.get("classification", prop_classes.get(property_key, "internal"))),
            compartments,
        )
    else:
        can_read_property = policy.can_read_classification(actor, prop_classes.get(property_key, "internal"))
    if not can_read_property:
        raise HTTPException(403, "not authorized for this property")
    if property_key not in mat["properties"]:
        raise HTTPException(404, "property not found")
    explanation = explain_materialized_property(db, obj, property_key)
    if explanation is None:
        explanation = explain_derived_property(db, obj, property_key, actor)
    if explanation is None:
        raise HTTPException(404, "property provenance not found")
    return PropertyProvenanceOut(**explanation)


@router.get("/objects/{rid}/explanation")
def get_object_explanation(rid: str, db: DbSession, actor: CurrentActor) -> dict[str, Any]:
    obj = _visible_object_model(db, rid, actor)
    explanation = explain_rule_conclusion(db, obj, actor)
    if explanation is None:
        raise HTTPException(404, "object explanation not found")
    return explanation


# ----------------------------------------------------------------- actions
@router.post("/actions/{key}/invoke", response_model=ActionResult)
def invoke_action(key: str, req: ActionInvoke, db: DbSession, actor: CurrentActor) -> ActionResult:
    action = _action_type_for_actor(db, key, actor)
    return action_runtime.invoke(db, action, actor, req)


@router.post("/actions/{key}/preview", response_model=ActionResult)
def preview_action(key: str, req: ActionInvoke, db: DbSession, actor: CurrentActor) -> ActionResult:
    action = _action_type_for_actor(db, key, actor)
    preview_request = ActionInvoke(input=req.input, purpose=req.purpose, dry_run=True, approve=False)
    return action_runtime.invoke(db, action, actor, preview_request)


def _writeback_targets(edits: list[dict]) -> list[dict[str, str]]:
    targets: list[dict[str, str]] = []
    for edit in edits:
        if edit.get("op") == "unlink" and edit.get("link_type") == "accessedAsset":
            from_rid = edit.get("from_rid")
            to_rid = edit.get("to_rid")
            if isinstance(from_rid, str) and isinstance(to_rid, str):
                targets.append({"person_rid": from_rid, "asset_rid": to_rid})
    return targets


def _writeback_statuses(db: Session, audit: AuditLogModel) -> list[dict[str, Any]]:
    targets = _writeback_targets(audit.edits)
    if not targets:
        return []
    rows = (
        db.execute(
            select(WritebackAttemptModel)
            .where(WritebackAttemptModel.action_key == audit.action_key)
            .order_by(WritebackAttemptModel.id)
        )
        .scalars()
        .all()
    )
    return [
        {
            "id": row.id,
            "adapter": row.adapter,
            "status": row.status,
            "target": row.target,
            "result": row.result,
            "attempted_at": row.attempted_at.isoformat(),
        }
        for row in rows
        if row.target in targets
    ]


@router.get("/actions/executions/{audit_id}")
def get_action_execution(audit_id: int, db: DbSession, actor: CurrentActor) -> dict[str, Any]:
    audit = db.get(AuditLogModel, audit_id)
    if audit is None:
        raise HTTPException(404, "action execution not found")
    if audit.actor != actor.id and not policy.can_perform_action(actor, audit.action_key):
        raise HTTPException(403, "not authorized for this action execution")

    approval = None
    approval_id = audit.decision.get("approval_id")
    if isinstance(approval_id, int):
        approval_row = db.get(ApprovalRequestModel, approval_id)
        if approval_row is not None:
            approval = {
                "id": approval_row.id,
                "status": approval_row.status,
                "requested_by": approval_row.requested_by,
                "decided_by": approval_row.decided_by,
                "decided_at": approval_row.decided_at.isoformat() if approval_row.decided_at else None,
            }
    return {
        "audit_id": audit.id,
        "action_key": audit.action_key,
        "actor": audit.actor,
        "status": audit.status,
        "decision": audit.decision,
        "simulation": audit.simulation,
        "edits": audit.edits,
        "approval": approval,
        "writebacks": _writeback_statuses(db, audit),
    }


@router.post("/approvals/{approval_id}/approve", response_model=ActionResult)
def approve_action(approval_id: int, db: DbSession, actor: CurrentActor) -> ActionResult:
    approval = db.get(ApprovalRequestModel, approval_id)
    if approval is None:
        raise HTTPException(404, "approval request not found")
    if approval.status != "pending":
        raise HTTPException(409, "approval request is not pending")
    action = _action_type_for_actor(db, approval.action_key, actor)

    result = action_runtime.invoke(
        db,
        action,
        actor,
        ActionInvoke(input=approval.request_input, purpose=approval.purpose, dry_run=False, approve=True),
        approved_by_approval_id=approval.id,
    )
    return result


@router.post("/approvals/{approval_id}/reject", response_model=ActionResult)
def reject_action(approval_id: int, db: DbSession, actor: CurrentActor) -> ActionResult:
    approval = db.get(ApprovalRequestModel, approval_id)
    if approval is None:
        raise HTTPException(404, "approval request not found")
    if approval.status != "pending":
        raise HTTPException(409, "approval request is not pending")
    _action_type_for_actor(db, approval.action_key, actor)
    if not policy.can_perform_action(actor, approval.action_key):
        raise HTTPException(403, "actor lacks permission for this approval")

    approval.status = "rejected"
    approval.decided_by = actor.id
    approval.decided_at = dt.datetime.now(dt.UTC)
    audit = write_audit(
        db,
        actor=actor.id,
        action_key=approval.action_key,
        purpose=approval.purpose,
        decision={
            "allowed": False,
            "approval_decision": "rejected",
            "approval_id": approval.id,
        },
        edits=[],
        simulation=approval.simulation,
        status="denied",
    )
    db.commit()
    return ActionResult(
        status="denied",
        edits=[],
        simulation=approval.simulation,
        reason="approval request rejected",
        audit_id=audit.id,
        approval_id=approval.id,
    )


# ----------------------------------------------------------------- audit / edits
REDACTED_RID = "[redacted-rid]"
REDACTED_PROPERTY = "[redacted-property]"


def _rid_visible_to_actor(db: Session, actor: Actor, rid: str) -> bool:
    visibility_clause = policy.object_visibility_predicate(actor).to_sqlalchemy(db.get_bind().dialect.name)
    if visibility_clause is False:
        return False
    visible_types = policy.tenant_visible_object_types(db, actor)
    if not visible_types:
        return False
    visibility_filter: Any = visibility_clause
    visible_rid = db.execute(
        select(ObjectModel.rid)
        .where(
            ObjectModel.rid == rid,
            ObjectModel.type.in_(visible_types),
            ObjectModel.deleted.is_(False),
            visibility_filter,
        )
        .limit(1)
    ).scalar_one_or_none()
    return visible_rid is not None


def _visible_object_type_for_rid(db: Session, actor: Actor, rid: str) -> str | None:
    visibility_clause = policy.object_visibility_predicate(actor).to_sqlalchemy(db.get_bind().dialect.name)
    if visibility_clause is False:
        return None
    visible_types = policy.tenant_visible_object_types(db, actor)
    if not visible_types:
        return None
    visibility_filter: Any = visibility_clause
    object_type = db.execute(
        select(ObjectModel.type)
        .where(
            ObjectModel.rid == rid,
            ObjectModel.type.in_(visible_types),
            ObjectModel.deleted.is_(False),
            visibility_filter,
        )
        .limit(1)
    ).scalar_one_or_none()
    return str(object_type) if object_type is not None else None


def _can_read_target_property(db: Session, actor: Actor, target_rid: str | None, property_key: str) -> bool:
    if target_rid is None:
        return False
    object_type = _visible_object_type_for_rid(db, actor, target_rid)
    if object_type is None:
        return False
    property_classifications = _property_classifications(db, object_type)
    return policy.can_read_classification(actor, property_classifications.get(property_key, "internal"))


def _sanitize_rids_for_actor(db: Session, actor: Actor, value: Any) -> Any:
    if isinstance(value, str):
        if not value.startswith("ri."):
            return value
        if _rid_visible_to_actor(db, actor, value):
            return value
        return REDACTED_RID
    if isinstance(value, list):
        return [_sanitize_rids_for_actor(db, actor, item) for item in value]
    if isinstance(value, dict):
        return {key: _sanitize_rids_for_actor(db, actor, nested) for key, nested in value.items()}
    return value


def _sanitize_edit_payload_for_actor(db: Session, actor: Actor, target_rid: str | None, payload: Any) -> Any:
    sanitized = _sanitize_rids_for_actor(db, actor, payload)
    if not isinstance(sanitized, dict):
        return sanitized
    property_key = sanitized.get("property")
    if sanitized.get("op") == "modify" and isinstance(property_key, str):
        if not _can_read_target_property(db, actor, target_rid, property_key):
            sanitized = dict(sanitized)
            sanitized["property"] = REDACTED_PROPERTY
            if "value" in sanitized:
                sanitized["value"] = REDACTED_PROPERTY
    return sanitized


@router.get("/audit")
def list_audit(db: DbSession, actor: CurrentActor, limit: int = 50) -> list[dict]:
    if not policy.can_read_audit_logs(actor):
        raise HTTPException(403, "audit log access requires audit role")
    rows = db.execute(select(AuditLogModel).order_by(AuditLogModel.id.desc()).limit(limit)).scalars().all()
    return [
        {
            "id": r.id,
            "ts": r.ts.isoformat(),
            "actor": r.actor,
            "action": r.action_key,
            "status": r.status,
            "decision": _sanitize_rids_for_actor(db, actor, r.decision),
            "edits": _sanitize_rids_for_actor(db, actor, r.edits),
        }
        for r in rows
    ]


@router.get("/edits")
def list_edits(db: DbSession, actor: CurrentActor, limit: int = 50) -> list[dict]:
    if not policy.can_read_audit_logs(actor):
        raise HTTPException(403, "edit log access requires audit role")
    rows = db.execute(select(EditLogModel).order_by(EditLogModel.id.desc()).limit(limit)).scalars().all()
    return [
        {
            "id": r.id,
            "ts": r.ts.isoformat(),
            "op": r.op,
            "target": _sanitize_rids_for_actor(db, actor, r.target_rid),
            "actor": r.actor,
            "action": r.action_key,
            "payload": _sanitize_rids_for_actor(db, actor, r.payload),
        }
        for r in rows
    ]
