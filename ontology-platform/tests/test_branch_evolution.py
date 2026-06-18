from tests.test_smoke import ALICE, BOB, client


def test_branch_change_proposal_returns_expand_impact_analysis() -> None:
    branch_key = "risk-schema-p6-2-expand"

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
            "property_key": "ownerTeam",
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
        json={"branch": "risk-schema-p6-2-denied", "base_branch": "main"},
        headers=ALICE,
    )

    assert response.status_code == 403
