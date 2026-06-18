import uuid

from sqlalchemy import event, select

from app.db import SessionLocal, engine
from app.models import AuditLogModel, ObjectModel, PropertyTypeModel, TenantModel
from tests.test_smoke import ALICE, BOB, client


def _unique_key(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _create_branch(branch_key: str) -> None:
    assert (
        client.post(
            "/platform/tenants/default/packages/enterprise_access_risk/branches",
            json={"branch": branch_key, "base_branch": "main"},
            headers=BOB,
        ).status_code
        == 201
    )


def _propose_optional_property(branch_key: str, property_key: str) -> None:
    assert (
        client.post(
            f"/platform/tenants/default/packages/enterprise_access_risk/branches/{branch_key}/changes",
            json={
                "change_type": "add_property",
                "target_type": "RiskFinding",
                "property_key": property_key,
                "payload": {
                    "data_type": "string",
                    "classification": "internal",
                    "write_mode": "pipeline-backed",
                    "required": False,
                },
            },
            headers=BOB,
        ).status_code
        == 201
    )


def test_branch_change_proposal_returns_expand_impact_analysis() -> None:
    branch_key = _unique_key("risk-schema-p6-2-expand")
    property_key = _unique_key("ownerTeam")

    branch = client.post(
        "/platform/tenants/default/packages/enterprise_access_risk/branches",
        json={"branch": branch_key, "base_branch": "main"},
        headers=BOB,
    )
    change = client.post(
        f"/platform/tenants/default/packages/enterprise_access_risk/branches/{branch_key}/changes",
        json={
            "change_type": "add_property",
            "target_type": "RiskFinding",
            "property_key": property_key,
            "payload": {
                "data_type": "string",
                "classification": "internal",
                "write_mode": "pipeline-backed",
                "required": False,
            },
        },
        headers=BOB,
    )
    listed = client.get(
        "/platform/tenants/default/packages/enterprise_access_risk/branches",
        headers=BOB,
    )

    assert branch.status_code == 201
    assert change.status_code == 201
    assert listed.status_code == 200
    assert any(item["branch"] == branch_key for item in listed.json()["branches"])
    body = change.json()
    assert body["branch"] == branch_key
    assert body["change_type"] == "add_property"
    assert body["phase"] == "expand"
    assert body["status"] == "proposed"
    assert body["impact"]["compatible"] is True
    assert body["impact"]["requires_backfill"] is False
    assert body["impact"]["existing_property"] is False
    assert body["impact"]["object_count"] >= 1


def test_branch_change_proposal_requires_tenant_admin() -> None:
    response = client.post(
        "/platform/tenants/default/packages/enterprise_access_risk/branches",
        json={"branch": _unique_key("risk-schema-p6-2-denied"), "base_branch": "main"},
        headers=ALICE,
    )

    assert response.status_code == 403


def test_duplicate_branch_change_proposal_is_rejected_before_merge() -> None:
    branch_key = _unique_key("risk-schema-p6-2-duplicate")
    property_key = _unique_key("duplicateOwner")
    _create_branch(branch_key)
    _propose_optional_property(branch_key, property_key)

    duplicate = client.post(
        f"/platform/tenants/default/packages/enterprise_access_risk/branches/{branch_key}/changes",
        json={
            "change_type": "add_property",
            "target_type": "RiskFinding",
            "property_key": property_key,
            "payload": {
                "data_type": "string",
                "classification": "internal",
                "write_mode": "pipeline-backed",
                "required": False,
            },
        },
        headers=BOB,
    )
    merged = client.post(
        f"/platform/tenants/default/packages/enterprise_access_risk/branches/{branch_key}/merge",
        headers=BOB,
    )

    assert duplicate.status_code == 409
    assert merged.status_code == 200
    assert merged.json()["applied_changes"] == 1


def test_expand_branch_merge_applies_optional_property_to_main_ontology() -> None:
    branch_key = _unique_key("risk-schema-p6-2-merge")
    property_key = _unique_key("reviewOwner")

    _create_branch(branch_key)
    _propose_optional_property(branch_key, property_key)

    merged = client.post(
        f"/platform/tenants/default/packages/enterprise_access_risk/branches/{branch_key}/merge",
        headers=BOB,
    )
    object_types = client.get("/ontology/object-types/RiskFinding", headers=BOB)

    assert merged.status_code == 200
    assert merged.json()["status"] == "merged"
    assert merged.json()["phases"] == ["expand"]
    assert merged.json()["applied_changes"] == 1
    assert merged.json()["audit_id"] > 0
    assert any(prop["key"] == property_key for prop in object_types.json()["properties"])


def test_branch_merge_blocks_stale_base_schema_version() -> None:
    first_branch = _unique_key("risk-schema-p6-2-drift-first")
    second_branch = _unique_key("risk-schema-p6-2-drift-second")
    first_property = _unique_key("driftFirst")
    second_property = _unique_key("driftSecond")
    _create_branch(first_branch)
    _create_branch(second_branch)
    _propose_optional_property(first_branch, first_property)
    _propose_optional_property(second_branch, second_property)

    first_merge = client.post(
        f"/platform/tenants/default/packages/enterprise_access_risk/branches/{first_branch}/merge",
        headers=BOB,
    )
    stale_merge = client.post(
        f"/platform/tenants/default/packages/enterprise_access_risk/branches/{second_branch}/merge",
        headers=BOB,
    )

    assert first_merge.status_code == 200
    assert stale_merge.status_code == 409
    assert "schema drift" in stale_merge.json()["detail"]


def test_branch_merge_uses_atomic_schema_version_increment() -> None:
    branch_key = _unique_key("risk-schema-p6-2-atomic-ver")
    property_key = _unique_key("atomicVersion")
    statements: list[str] = []

    def capture_sql(_conn, _cursor, statement, _parameters, _context, _executemany) -> None:
        statements.append(statement)

    _create_branch(branch_key)
    _propose_optional_property(branch_key, property_key)
    event.listen(engine, "before_cursor_execute", capture_sql)
    try:
        merged = client.post(
            f"/platform/tenants/default/packages/enterprise_access_risk/branches/{branch_key}/merge",
            headers=BOB,
        )
    finally:
        event.remove(engine, "before_cursor_execute", capture_sql)

    normalized = [statement.replace("\n", " ").lower() for statement in statements]
    assert merged.status_code == 200
    assert any("update object_type set schema_ver=(object_type.schema_ver +" in statement for statement in normalized)


def test_rollback_merged_expand_branch_removes_unpopulated_property_and_audits() -> None:
    branch_key = _unique_key("risk-schema-p6-2-rollback")
    property_key = _unique_key("rollbackOwner")
    _create_branch(branch_key)
    _propose_optional_property(branch_key, property_key)
    assert (
        client.post(
            f"/platform/tenants/default/packages/enterprise_access_risk/branches/{branch_key}/merge",
            headers=BOB,
        ).status_code
        == 200
    )

    rollback = client.post(
        f"/platform/tenants/default/packages/enterprise_access_risk/branches/{branch_key}/rollback",
        headers=BOB,
    )
    object_type = client.get("/ontology/object-types/RiskFinding", headers=BOB)

    assert rollback.status_code == 200
    body = rollback.json()
    assert body["status"] == "rolled_back"
    assert body["rolled_back_changes"] == 1
    assert body["rolled_back_change_ids"] == [body["changes"][0]["id"]]
    assert body["changes"][0]["status"] == "merged"
    assert not any(prop["key"] == property_key for prop in object_type.json()["properties"])
    with SessionLocal() as db:
        audit = db.get(AuditLogModel, body["audit_id"])
        property_row = db.execute(
            select(PropertyTypeModel).where(
                PropertyTypeModel.object_type_key == "RiskFinding",
                PropertyTypeModel.key == property_key,
            )
        ).scalar_one_or_none()
    assert audit is not None
    assert audit.action_key == "ontology.branch.rollback"
    assert audit.status == "rolled_back"
    assert audit.decision["branch"] == branch_key
    rollback_check = audit.simulation["rollback_checks"][0]
    assert rollback_check["property"]["key"] == property_key
    assert rollback_check["property"]["write_mode"] == "pipeline-backed"
    assert rollback_check["populated_count"] == 0
    assert rollback_check["schema_ver_after"] == rollback_check["schema_ver_before"] + 1
    assert audit.edits[0]["property"]["classification"] == "internal"
    assert property_row is None


def test_rollback_branch_with_populated_property_is_blocked() -> None:
    branch_key = _unique_key("risk-schema-p6-2-rollback-block")
    property_key = _unique_key("rollbackBlock")
    _create_branch(branch_key)
    _propose_optional_property(branch_key, property_key)
    assert (
        client.post(
            f"/platform/tenants/default/packages/enterprise_access_risk/branches/{branch_key}/merge",
            headers=BOB,
        ).status_code
        == 200
    )

    with SessionLocal() as db:
        finding = db.get(ObjectModel, "ri.riskfinding.rf1")
        assert finding is not None
        finding.properties = {**finding.properties, property_key: "assigned"}
        db.commit()

    rollback = client.post(
        f"/platform/tenants/default/packages/enterprise_access_risk/branches/{branch_key}/rollback",
        headers=BOB,
    )
    object_type = client.get("/ontology/object-types/RiskFinding", headers=BOB)

    assert rollback.status_code == 409
    assert any(prop["key"] == property_key for prop in object_type.json()["properties"])


def test_rollback_checks_populated_values_across_all_tenants() -> None:
    branch_key = _unique_key("risk-schema-p6-2-rollback-tenant-block")
    property_key = _unique_key("tenantRollbackBlock")
    tenant_key = _unique_key("rollback-tenant")
    _create_branch(branch_key)
    _propose_optional_property(branch_key, property_key)
    assert (
        client.post(
            f"/platform/tenants/default/packages/enterprise_access_risk/branches/{branch_key}/merge",
            headers=BOB,
        ).status_code
        == 200
    )

    with SessionLocal() as db:
        db.add(TenantModel(key=tenant_key, display_name=tenant_key))
        db.add(
            ObjectModel(
                rid=f"ri.riskfinding.{tenant_key}",
                tenant_key=tenant_key,
                type="RiskFinding",
                primary_key={"id": tenant_key},
                properties={property_key: "assigned"},
                security={"classification": "internal"},
            )
        )
        db.commit()

    rollback = client.post(
        f"/platform/tenants/default/packages/enterprise_access_risk/branches/{branch_key}/rollback",
        headers=BOB,
    )

    assert rollback.status_code == 409


def test_abandon_open_branch_rejects_proposed_changes_and_audits() -> None:
    branch_key = _unique_key("risk-schema-p6-2-abandon")
    property_key = _unique_key("abandonedOwner")
    _create_branch(branch_key)
    _propose_optional_property(branch_key, property_key)

    abandoned = client.post(
        f"/platform/tenants/default/packages/enterprise_access_risk/branches/{branch_key}/abandon",
        headers=BOB,
    )
    merged = client.post(
        f"/platform/tenants/default/packages/enterprise_access_risk/branches/{branch_key}/merge",
        headers=BOB,
    )
    object_type = client.get("/ontology/object-types/RiskFinding", headers=BOB)

    assert abandoned.status_code == 200
    body = abandoned.json()
    assert body["status"] == "abandoned"
    assert body["rejected_changes"] == 1
    assert body["changes"][0]["status"] == "rejected"
    assert merged.status_code == 409
    assert not any(prop["key"] == property_key for prop in object_type.json()["properties"])
    with SessionLocal() as db:
        audit = db.get(AuditLogModel, body["audit_id"])
    assert audit is not None
    assert audit.action_key == "ontology.branch.abandon"
    assert audit.status == "abandoned"
    assert audit.decision["branch"] == branch_key


def test_abandon_branch_requires_tenant_admin() -> None:
    branch_key = _unique_key("risk-schema-p6-2-abandon-denied")
    _create_branch(branch_key)

    denied = client.post(
        f"/platform/tenants/default/packages/enterprise_access_risk/branches/{branch_key}/abandon",
        headers=ALICE,
    )

    assert denied.status_code == 403


def test_contract_merge_is_blocked_until_impact_is_compatible() -> None:
    branch_key = _unique_key("risk-schema-p6-2-contract-block")

    assert (
        client.post(
            "/platform/tenants/default/packages/enterprise_access_risk/branches",
            json={"branch": branch_key, "base_branch": "main"},
            headers=BOB,
        ).status_code
        == 201
    )
    change = client.post(
        f"/platform/tenants/default/packages/enterprise_access_risk/branches/{branch_key}/changes",
        json={
            "change_type": "remove_property",
            "target_type": "RiskFinding",
            "property_key": "status",
            "payload": {},
        },
        headers=BOB,
    )
    merged = client.post(
        f"/platform/tenants/default/packages/enterprise_access_risk/branches/{branch_key}/merge",
        headers=BOB,
    )

    assert change.status_code == 201
    assert change.json()["phase"] == "contract"
    assert change.json()["impact"]["compatible"] is False
    assert merged.status_code == 409


def test_safe_migrate_and_contract_branch_changes_can_merge() -> None:
    property_key = _unique_key("emcOwner")
    expand_branch = _unique_key("risk-schema-p6-2-emc-expand")
    migrate_branch = _unique_key("risk-schema-p6-2-emc-migrate")
    contract_branch = _unique_key("risk-schema-p6-2-emc-contract")

    _create_branch(expand_branch)
    _propose_optional_property(expand_branch, property_key)
    assert (
        client.post(
            f"/platform/tenants/default/packages/enterprise_access_risk/branches/{expand_branch}/merge",
            headers=BOB,
        ).status_code
        == 200
    )

    _create_branch(migrate_branch)
    migrate_change = client.post(
        f"/platform/tenants/default/packages/enterprise_access_risk/branches/{migrate_branch}/changes",
        json={
            "change_type": "change_property_classification",
            "target_type": "RiskFinding",
            "property_key": property_key,
            "payload": {"classification": "confidential"},
        },
        headers=BOB,
    )
    migrate_merge = client.post(
        f"/platform/tenants/default/packages/enterprise_access_risk/branches/{migrate_branch}/merge",
        headers=BOB,
    )
    migrated_type = client.get("/ontology/object-types/RiskFinding", headers=BOB)
    migrated_property = next(prop for prop in migrated_type.json()["properties"] if prop["key"] == property_key)

    assert migrate_change.status_code == 201
    assert migrate_change.json()["phase"] == "migrate"
    assert migrate_change.json()["impact"]["compatible"] is True
    assert migrate_merge.status_code == 200
    assert migrate_merge.json()["phases"] == ["migrate"]
    assert migrated_property["classification"] == "confidential"

    _create_branch(contract_branch)
    contract_change = client.post(
        f"/platform/tenants/default/packages/enterprise_access_risk/branches/{contract_branch}/changes",
        json={
            "change_type": "remove_property",
            "target_type": "RiskFinding",
            "property_key": property_key,
            "payload": {},
        },
        headers=BOB,
    )
    contract_merge = client.post(
        f"/platform/tenants/default/packages/enterprise_access_risk/branches/{contract_branch}/merge",
        headers=BOB,
    )
    contracted_type = client.get("/ontology/object-types/RiskFinding", headers=BOB)

    assert contract_change.status_code == 201
    assert contract_change.json()["phase"] == "contract"
    assert contract_change.json()["impact"]["compatible"] is True
    assert contract_merge.status_code == 200
    assert contract_merge.json()["phases"] == ["contract"]
    assert not any(prop["key"] == property_key for prop in contracted_type.json()["properties"])


def test_migrate_and_contract_branch_rollbacks_restore_schema() -> None:
    property_key = _unique_key("rollbackEmcOwner")
    expand_branch = _unique_key("risk-schema-p6-2-emc-rollback-expand")
    migrate_branch = _unique_key("risk-schema-p6-2-emc-rollback-migrate")
    contract_branch = _unique_key("risk-schema-p6-2-emc-rollback-contract")

    _create_branch(expand_branch)
    _propose_optional_property(expand_branch, property_key)
    assert (
        client.post(
            f"/platform/tenants/default/packages/enterprise_access_risk/branches/{expand_branch}/merge",
            headers=BOB,
        ).status_code
        == 200
    )

    _create_branch(migrate_branch)
    assert (
        client.post(
            f"/platform/tenants/default/packages/enterprise_access_risk/branches/{migrate_branch}/changes",
            json={
                "change_type": "change_property_classification",
                "target_type": "RiskFinding",
                "property_key": property_key,
                "payload": {"classification": "confidential"},
            },
            headers=BOB,
        ).status_code
        == 201
    )
    assert (
        client.post(
            f"/platform/tenants/default/packages/enterprise_access_risk/branches/{migrate_branch}/merge",
            headers=BOB,
        ).status_code
        == 200
    )

    migrate_rollback = client.post(
        f"/platform/tenants/default/packages/enterprise_access_risk/branches/{migrate_branch}/rollback",
        headers=BOB,
    )
    after_migrate_rollback = client.get("/ontology/object-types/RiskFinding", headers=BOB)
    migrated_property = next(
        prop for prop in after_migrate_rollback.json()["properties"] if prop["key"] == property_key
    )

    assert migrate_rollback.status_code == 200
    assert migrated_property["classification"] == "internal"

    _create_branch(contract_branch)
    assert (
        client.post(
            f"/platform/tenants/default/packages/enterprise_access_risk/branches/{contract_branch}/changes",
            json={
                "change_type": "remove_property",
                "target_type": "RiskFinding",
                "property_key": property_key,
                "payload": {},
            },
            headers=BOB,
        ).status_code
        == 201
    )
    assert (
        client.post(
            f"/platform/tenants/default/packages/enterprise_access_risk/branches/{contract_branch}/merge",
            headers=BOB,
        ).status_code
        == 200
    )

    contract_rollback = client.post(
        f"/platform/tenants/default/packages/enterprise_access_risk/branches/{contract_branch}/rollback",
        headers=BOB,
    )
    after_contract_rollback = client.get("/ontology/object-types/RiskFinding", headers=BOB)
    restored_property = next(
        prop for prop in after_contract_rollback.json()["properties"] if prop["key"] == property_key
    )

    assert contract_rollback.status_code == 200
    assert restored_property["classification"] == "internal"
    with SessionLocal() as db:
        audit = db.get(AuditLogModel, contract_rollback.json()["audit_id"])
    assert audit is not None
    assert audit.edits[0]["op"] == "add_property"
