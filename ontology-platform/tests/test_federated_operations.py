import uuid

from app.db import SessionLocal
from app.models import AuditLogModel
from tests.test_smoke import ALICE, BOB, client


def _site_key(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _register_site(prefix: str, role: str, rpo_seconds: int = 300, rto_seconds: int = 900) -> str:
    site_key = _site_key(prefix)
    response = client.post(
        "/platform/tenants/default/deployment-sites",
        headers=BOB,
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

    assert audit is not None
    assert audit.action_key == "platform.deployment_site.register"
    assert audit.status == "recorded"
    assert audit.decision["tenant_key"] == "default"
    assert audit.decision["site_key"] == site_key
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

    assert audit is not None
    assert audit.action_key == "platform.dr_run.record"
    assert audit.status == "recorded"
    assert audit.decision["rpo_met"] is True
    assert audit.decision["rto_met"] is True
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
