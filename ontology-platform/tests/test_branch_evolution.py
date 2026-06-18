import uuid

from tests.test_smoke import ALICE, BOB, client


def _unique_key(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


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


def test_expand_branch_merge_applies_optional_property_to_main_ontology() -> None:
    branch_key = _unique_key("risk-schema-p6-2-merge")
    property_key = _unique_key("reviewOwner")

    assert (
        client.post(
            "/platform/tenants/default/packages/enterprise_access_risk/branches",
            json={"branch": branch_key, "base_branch": "main"},
            headers=BOB,
        ).status_code
        == 201
    )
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

    merged = client.post(
        f"/platform/tenants/default/packages/enterprise_access_risk/branches/{branch_key}/merge",
        headers=BOB,
    )
    object_types = client.get("/ontology/object-types/RiskFinding", headers=BOB)

    assert merged.status_code == 200
    assert merged.json()["status"] == "merged"
    assert merged.json()["phases"] == ["expand"]
    assert merged.json()["applied_changes"] == 1
    assert any(prop["key"] == property_key for prop in object_types.json()["properties"])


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
