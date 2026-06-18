import datetime as dt
import uuid

from app.db import SessionLocal
from app.models import (
    AuditLogModel,
    ComplianceEvidenceBundleModel,
    DeploymentHealthEvidenceModel,
    DeploymentRecoveryRunModel,
    TenantMembershipModel,
    TenantModel,
)
from tests.test_smoke import ALICE, BOB, client


def _site_key(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _tenant_headers(actor_id: str, tenant_key: str) -> dict[str, str]:
    return {"X-Actor-Id": actor_id, "X-Tenant-Id": tenant_key}


def _ensure_tenant(tenant_key: str) -> None:
    with SessionLocal() as db:
        if db.get(TenantModel, tenant_key) is None:
            db.add(TenantModel(key=tenant_key, display_name=tenant_key))
        for actor_id, roles in {"bob": ["security-admin", "admin"], "carol": ["auditor"]}.items():
            if db.get(TenantMembershipModel, {"tenant_key": tenant_key, "actor_id": actor_id}) is None:
                db.add(TenantMembershipModel(tenant_key=tenant_key, actor_id=actor_id, roles=roles))
        db.commit()


def _register_site(
    prefix: str,
    role: str,
    rpo_seconds: int = 300,
    rto_seconds: int = 900,
    tenant_key: str = "default",
    headers: dict[str, str] | None = None,
) -> str:
    site_key = _site_key(prefix)
    response = client.post(
        f"/platform/tenants/{tenant_key}/deployment-sites",
        headers=headers or BOB,
        json={
            "site_key": site_key,
            "display_name": site_key,
            "region": "us-east-1" if role == "primary" else "us-west-2",
            "role": role,
            "status": "healthy",
            "rpo_seconds": rpo_seconds,
            "rto_seconds": rto_seconds,
            "replication_lag_seconds": min(rpo_seconds, 30),
            "last_restore_duration_seconds": min(rto_seconds, 120),
            "evidence": {"probe_id": f"probe-{site_key}"},
        },
    )
    assert response.status_code == 201
    return site_key


def test_deployment_site_registration_records_health_evidence_and_audit() -> None:
    site_key = _site_key("p6-5-use1")

    response = client.post(
        "/platform/tenants/default/deployment-sites",
        headers=BOB,
        json={
            "site_key": site_key,
            "display_name": "US East Primary",
            "region": "us-east-1",
            "role": "primary",
            "status": "healthy",
            "rpo_seconds": 300,
            "rto_seconds": 900,
            "replication_lag_seconds": 42,
            "last_restore_duration_seconds": 420,
            "evidence": {"probe_id": f"probe-{site_key}", "source": "synthetic-drill"},
        },
    )

    assert response.status_code == 201
    body = response.json()
    assert body["tenant_key"] == "default"
    assert body["site_key"] == site_key
    assert body["role"] == "primary"
    assert body["region"] == "us-east-1"
    assert body["health"]["status"] == "healthy"
    assert body["health"]["replication_lag_seconds"] == 42
    assert body["health"]["rpo_seconds"] == 300
    assert body["health"]["rto_seconds"] == 900
    assert body["health"]["rpo_met"] is True
    assert body["health"]["rto_met"] is True
    assert body["health"]["audit_id"] == body["audit_id"]

    with SessionLocal() as db:
        audit = db.get(AuditLogModel, body["audit_id"])
        health = (
            db.query(DeploymentHealthEvidenceModel)
            .filter(DeploymentHealthEvidenceModel.audit_id == body["audit_id"])
            .one()
        )

    assert audit is not None
    assert audit.action_key == "platform.deployment_site.register"
    assert audit.status == "recorded"
    assert audit.decision["tenant_key"] == "default"
    assert audit.decision["site_key"] == site_key
    assert audit.simulation["health"]["evidence_hash"] == health.evidence_hash
    assert audit.edits[0]["op"] == "register_deployment_site"


def test_deployment_site_registration_requires_tenant_admin() -> None:
    response = client.post(
        "/platform/tenants/default/deployment-sites",
        headers=ALICE,
        json={
            "site_key": _site_key("p6-5-denied"),
            "display_name": "Denied Site",
            "region": "us-west-2",
            "role": "secondary",
            "status": "healthy",
            "rpo_seconds": 300,
            "rto_seconds": 900,
            "replication_lag_seconds": 1,
            "last_restore_duration_seconds": 60,
            "evidence": {"probe_id": "denied"},
        },
    )

    assert response.status_code == 403


def test_deployment_site_list_is_tenant_scoped_and_exposes_health_evidence() -> None:
    site_key = _site_key("p6-5-euw")
    created = client.post(
        "/platform/tenants/default/deployment-sites",
        headers=BOB,
        json={
            "site_key": site_key,
            "display_name": "EU West Secondary",
            "region": "eu-west-1",
            "role": "secondary",
            "status": "degraded",
            "rpo_seconds": 60,
            "rto_seconds": 600,
            "replication_lag_seconds": 75,
            "last_restore_duration_seconds": 480,
            "evidence": {"probe_id": f"probe-{site_key}", "source": "replication-monitor"},
        },
    )
    listed = client.get("/platform/tenants/default/deployment-sites", headers=BOB)
    cross_tenant = client.get(
        "/platform/tenants/default/deployment-sites",
        headers={"X-Actor-Id": "bob", "X-Tenant-Id": "acme"},
    )

    assert created.status_code == 201
    assert listed.status_code == 200
    assert cross_tenant.status_code in {403, 404}
    matching = [site for site in listed.json()["sites"] if site["site_key"] == site_key]
    assert len(matching) == 1
    assert matching[0]["health"]["rpo_met"] is False
    assert matching[0]["health"]["rto_met"] is True


def test_resilience_read_endpoints_require_admin_or_auditor() -> None:
    primary_site = _register_site("p6-5-read-primary", "primary")
    recovery_site = _register_site("p6-5-read-secondary", "secondary")
    plan_key = _site_key("p6-5-read-plan")
    assert (
        client.post(
            "/platform/tenants/default/dr-plans",
            headers=BOB,
            json={
                "plan_key": plan_key,
                "display_name": "Read Gate DR",
                "primary_site_key": primary_site,
                "recovery_site_key": recovery_site,
                "rpo_seconds": 120,
                "rto_seconds": 600,
                "runbook": {"steps": ["restore"]},
            },
        ).status_code
        == 201
    )

    sites = client.get("/platform/tenants/default/deployment-sites", headers=ALICE)
    plans = client.get("/platform/tenants/default/dr-plans", headers=ALICE)

    assert sites.status_code == 403
    assert plans.status_code == 403


def test_deployment_site_health_evidence_can_be_refreshed_append_only() -> None:
    site_key = _register_site("p6-5-refresh", "secondary", rpo_seconds=60)
    stale = client.post(
        f"/platform/tenants/default/deployment-sites/{site_key}/health-evidence",
        headers=BOB,
        json={
            "status": "degraded",
            "replication_lag_seconds": 75,
            "last_restore_duration_seconds": 480,
            "evidence": {"probe_id": f"probe-stale-{site_key}"},
        },
    )
    fresh = client.post(
        f"/platform/tenants/default/deployment-sites/{site_key}/health-evidence",
        headers=BOB,
        json={
            "status": "healthy",
            "replication_lag_seconds": 15,
            "last_restore_duration_seconds": 120,
            "evidence": {"probe_id": f"probe-fresh-{site_key}"},
        },
    )
    denied = client.post(
        f"/platform/tenants/default/deployment-sites/{site_key}/health-evidence",
        headers=ALICE,
        json={
            "status": "healthy",
            "replication_lag_seconds": 1,
            "last_restore_duration_seconds": 1,
            "evidence": {"probe_id": "denied"},
        },
    )
    listed = client.get("/platform/tenants/default/deployment-sites", headers=BOB)

    assert stale.status_code == 201
    assert stale.json()["health"]["rpo_met"] is False
    assert fresh.status_code == 201
    assert fresh.json()["health"]["rpo_met"] is True
    assert fresh.json()["health"]["evidence"]["probe_id"] == f"probe-fresh-{site_key}"
    assert denied.status_code == 403
    matching = [site for site in listed.json()["sites"] if site["site_key"] == site_key]
    assert len(matching) == 1
    assert matching[0]["health"]["evidence"]["probe_id"] == f"probe-fresh-{site_key}"
    assert matching[0]["health"]["status"] == "healthy"

    with SessionLocal() as db:
        rows = (
            db.query(DeploymentHealthEvidenceModel)
            .filter(DeploymentHealthEvidenceModel.site_key == site_key)
            .order_by(DeploymentHealthEvidenceModel.id)
            .all()
        )

    assert len(rows) == 3


def test_dr_plan_records_backup_restore_run_evidence_and_audit() -> None:
    primary_site = _register_site("p6-5-dr-primary", "primary")
    recovery_site = _register_site("p6-5-dr-secondary", "secondary")
    plan_key = _site_key("p6-5-plan")

    plan = client.post(
        "/platform/tenants/default/dr-plans",
        headers=BOB,
        json={
            "plan_key": plan_key,
            "display_name": "Access Risk DR",
            "primary_site_key": primary_site,
            "recovery_site_key": recovery_site,
            "rpo_seconds": 120,
            "rto_seconds": 600,
            "runbook": {"steps": ["snapshot", "restore", "verify-objectset"]},
        },
    )
    run = client.post(
        f"/platform/tenants/default/dr-plans/{plan_key}/runs",
        headers=BOB,
        json={
            "status": "passed",
            "backup_lag_seconds": 90,
            "restore_duration_seconds": 480,
            "evidence": {"backup_id": f"backup-{plan_key}", "restore_probe": "objectset-smoke"},
        },
    )
    listed = client.get("/platform/tenants/default/dr-plans", headers=BOB)

    assert plan.status_code == 201
    assert plan.json()["latest_run"] is None
    assert run.status_code == 201
    run_body = run.json()
    assert run_body["plan_key"] == plan_key
    assert run_body["latest_run"]["status"] == "passed"
    assert run_body["latest_run"]["rpo_met"] is True
    assert run_body["latest_run"]["rto_met"] is True
    assert run_body["latest_run"]["audit_id"] == run_body["audit_id"]

    matching = [item for item in listed.json()["plans"] if item["plan_key"] == plan_key]
    assert len(matching) == 1
    assert matching[0]["latest_run"]["backup_lag_seconds"] == 90

    with SessionLocal() as db:
        audit = db.get(AuditLogModel, run_body["audit_id"])
        run_row = (
            db.query(DeploymentRecoveryRunModel)
            .filter(DeploymentRecoveryRunModel.audit_id == run_body["audit_id"])
            .one()
        )

    assert audit is not None
    assert audit.action_key == "platform.dr_run.record"
    assert audit.status == "recorded"
    assert audit.decision["rpo_met"] is True
    assert audit.decision["rto_met"] is True
    assert audit.simulation["run"]["evidence_hash"] == run_row.evidence_hash
    assert audit.edits[0]["op"] == "record_dr_run"


def test_dr_plan_rejects_cross_or_unknown_sites() -> None:
    primary_site = _register_site("p6-5-dr-known", "primary")

    response = client.post(
        "/platform/tenants/default/dr-plans",
        headers=BOB,
        json={
            "plan_key": _site_key("p6-5-plan-missing"),
            "display_name": "Missing Recovery",
            "primary_site_key": primary_site,
            "recovery_site_key": "missing-site",
            "rpo_seconds": 120,
            "rto_seconds": 600,
            "runbook": {"steps": ["restore"]},
        },
    )

    assert response.status_code == 404


def test_dr_plan_requires_primary_and_recovery_site_roles() -> None:
    not_primary = _register_site("p6-5-role-secondary", "secondary")
    recovery_site = _register_site("p6-5-role-edge", "edge")

    response = client.post(
        "/platform/tenants/default/dr-plans",
        headers=BOB,
        json={
            "plan_key": _site_key("p6-5-role-plan"),
            "display_name": "Role Mismatch",
            "primary_site_key": not_primary,
            "recovery_site_key": recovery_site,
            "rpo_seconds": 120,
            "rto_seconds": 600,
            "runbook": {"steps": ["restore"]},
        },
    )

    assert response.status_code == 409


def test_compliance_bundle_records_platform_resilience_controls_for_auditor() -> None:
    tenant_key = _site_key("p6-5-compliance")
    _ensure_tenant(tenant_key)
    admin = _tenant_headers("bob", tenant_key)
    auditor = _tenant_headers("carol", tenant_key)
    primary_site = _register_site("p6-5-compliance-primary", "primary", tenant_key=tenant_key, headers=admin)
    recovery_site = _register_site("p6-5-compliance-secondary", "secondary", tenant_key=tenant_key, headers=admin)
    plan_key = _site_key("p6-5-compliance-plan")
    plan = client.post(
        f"/platform/tenants/{tenant_key}/dr-plans",
        headers=admin,
        json={
            "plan_key": plan_key,
            "display_name": "Compliance DR",
            "primary_site_key": primary_site,
            "recovery_site_key": recovery_site,
            "rpo_seconds": 300,
            "rto_seconds": 900,
            "runbook": {"steps": ["restore", "verify"]},
        },
    )
    run = client.post(
        f"/platform/tenants/{tenant_key}/dr-plans/{plan_key}/runs",
        headers=admin,
        json={
            "status": "passed",
            "backup_lag_seconds": 120,
            "restore_duration_seconds": 600,
            "evidence": {"drill": "quarterly"},
        },
    )

    bundle = client.post(
        f"/platform/tenants/{tenant_key}/compliance/evidence-bundles",
        headers=auditor,
        json={"bundle_key": _site_key("soc2-q2"), "scope": "platform_resilience"},
    )
    denied = client.post(
        f"/platform/tenants/{tenant_key}/compliance/evidence-bundles",
        headers={"X-Actor-Id": "alice", "X-Tenant-Id": tenant_key},
        json={"bundle_key": _site_key("soc2-denied"), "scope": "platform_resilience"},
    )

    assert plan.status_code == 201
    assert run.status_code == 201
    assert bundle.status_code == 201
    assert denied.status_code == 403
    body = bundle.json()
    assert body["tenant_key"] == tenant_key
    assert body["scope"] == "platform_resilience"
    assert body["status"] == "passed"
    controls = body["controls"]
    assert controls["audit_chain"]["passed"] is True
    assert controls["deployment_sites"]["passed"] is True
    assert controls["deployment_sites"]["checked"] == 2
    assert controls["disaster_recovery"]["passed"] is True
    assert controls["disaster_recovery"]["checked"] == 1

    with SessionLocal() as db:
        audit = db.get(AuditLogModel, body["audit_id"])
        bundle_row = (
            db.query(ComplianceEvidenceBundleModel)
            .filter(ComplianceEvidenceBundleModel.audit_id == body["audit_id"])
            .one()
        )

    assert audit is not None
    assert audit.action_key == "platform.compliance.evidence_bundle"
    assert audit.status == "passed"
    assert audit.simulation["controls_hash"] == bundle_row.evidence_hash
    assert audit.edits[0]["op"] == "generate_compliance_evidence_bundle"


def test_compliance_bundle_fails_when_resilience_evidence_is_stale() -> None:
    tenant_key = _site_key("p6-5-stale")
    _ensure_tenant(tenant_key)
    admin = _tenant_headers("bob", tenant_key)
    auditor = _tenant_headers("carol", tenant_key)
    primary_site = _register_site("p6-5-stale-primary", "primary", tenant_key=tenant_key, headers=admin)
    recovery_site = _register_site("p6-5-stale-secondary", "secondary", tenant_key=tenant_key, headers=admin)
    plan_key = _site_key("p6-5-stale-plan")
    assert (
        client.post(
            f"/platform/tenants/{tenant_key}/dr-plans",
            headers=admin,
            json={
                "plan_key": plan_key,
                "display_name": "Stale DR",
                "primary_site_key": primary_site,
                "recovery_site_key": recovery_site,
                "rpo_seconds": 300,
                "rto_seconds": 900,
                "runbook": {"steps": ["restore"]},
            },
        ).status_code
        == 201
    )
    assert (
        client.post(
            f"/platform/tenants/{tenant_key}/dr-plans/{plan_key}/runs",
            headers=admin,
            json={
                "status": "passed",
                "backup_lag_seconds": 120,
                "restore_duration_seconds": 600,
                "evidence": {"drill": "stale"},
            },
        ).status_code
        == 201
    )
    stale_time = dt.datetime.now(dt.UTC) - dt.timedelta(days=2)
    with SessionLocal() as db:
        health_rows = (
            db.query(DeploymentHealthEvidenceModel).filter(DeploymentHealthEvidenceModel.tenant_key == tenant_key).all()
        )
        run_rows = (
            db.query(DeploymentRecoveryRunModel).filter(DeploymentRecoveryRunModel.tenant_key == tenant_key).all()
        )
        assert health_rows
        assert run_rows
        for row in health_rows:
            row.observed_at = stale_time
        for row in run_rows:
            row.recorded_at = stale_time
        db.commit()

    bundle = client.post(
        f"/platform/tenants/{tenant_key}/compliance/evidence-bundles",
        headers=auditor,
        json={"bundle_key": _site_key("soc2-stale"), "scope": "platform_resilience"},
    )

    assert bundle.status_code == 201
    controls = bundle.json()["controls"]
    assert bundle.json()["status"] == "failed"
    assert controls["deployment_sites"]["passed"] is False
    assert controls["deployment_sites"]["stale_site_keys"]
    assert controls["disaster_recovery"]["passed"] is False
    assert controls["disaster_recovery"]["stale_run_plan_keys"] == [plan_key]


def test_compliance_bundle_fails_when_site_status_is_not_healthy() -> None:
    tenant_key = _site_key("p6-5-unhealthy")
    _ensure_tenant(tenant_key)
    admin = _tenant_headers("bob", tenant_key)
    auditor = _tenant_headers("carol", tenant_key)
    primary_site = _register_site("p6-5-unhealthy-primary", "primary", tenant_key=tenant_key, headers=admin)
    recovery_site = _register_site("p6-5-unhealthy-secondary", "secondary", tenant_key=tenant_key, headers=admin)
    with SessionLocal() as db:
        health = (
            db.query(DeploymentHealthEvidenceModel)
            .filter(
                DeploymentHealthEvidenceModel.tenant_key == tenant_key,
                DeploymentHealthEvidenceModel.site_key == recovery_site,
            )
            .one()
        )
        health.status = "unreachable"
        db.commit()
    plan_key = _site_key("p6-5-unhealthy-plan")
    assert (
        client.post(
            f"/platform/tenants/{tenant_key}/dr-plans",
            headers=admin,
            json={
                "plan_key": plan_key,
                "display_name": "Unhealthy Site DR",
                "primary_site_key": primary_site,
                "recovery_site_key": recovery_site,
                "rpo_seconds": 300,
                "rto_seconds": 900,
                "runbook": {"steps": ["restore"]},
            },
        ).status_code
        == 201
    )
    assert (
        client.post(
            f"/platform/tenants/{tenant_key}/dr-plans/{plan_key}/runs",
            headers=admin,
            json={
                "status": "passed",
                "backup_lag_seconds": 120,
                "restore_duration_seconds": 600,
                "evidence": {"drill": "unhealthy-site"},
            },
        ).status_code
        == 201
    )

    bundle = client.post(
        f"/platform/tenants/{tenant_key}/compliance/evidence-bundles",
        headers=auditor,
        json={"bundle_key": _site_key("soc2-unhealthy"), "scope": "platform_resilience"},
    )

    assert bundle.status_code == 201
    controls = bundle.json()["controls"]
    assert bundle.json()["status"] == "failed"
    assert controls["deployment_sites"]["passed"] is False
    assert controls["deployment_sites"]["unhealthy_site_keys"] == [recovery_site]
