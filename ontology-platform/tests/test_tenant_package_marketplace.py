from app.api.deps import USERS
from app.db import SessionLocal
from app.models import ObjectModel, ObjectSearchProjectionModel, OutboxModel, TenantMembershipModel, TenantModel
from app.projections.aggregate import aggregate_property_counts
from tests.test_smoke import ALICE, BOB, client

BOB_ACME = {"X-Actor-Id": "bob", "X-Tenant-Id": "acme"}


def _ensure_tenant_membership(tenant_key: str, actor_id: str = "bob") -> None:
    with SessionLocal() as db:
        if db.get(TenantMembershipModel, {"tenant_key": tenant_key, "actor_id": actor_id}) is None:
            db.add(
                TenantMembershipModel(
                    tenant_key=tenant_key,
                    actor_id=actor_id,
                    roles=["security-admin", "admin"],
                )
            )
            db.commit()


def test_tenant_package_install_is_scoped_to_current_tenant() -> None:
    with SessionLocal() as db:
        if db.get(TenantModel, "acme") is None:
            db.add(TenantModel(key="acme", display_name="Acme"))
            db.commit()
    _ensure_tenant_membership("acme")

    package_catalog = client.get("/platform/packages", headers=BOB)
    installed = client.post(
        "/platform/tenants/default/packages/enterprise_access_risk/install",
        headers=BOB,
    )
    visible_to_default = client.get("/platform/tenants/default/packages", headers=BOB)
    cross_tenant_probe = client.get("/platform/tenants/default/packages", headers=BOB_ACME)
    visible_to_acme = client.get("/platform/tenants/acme/packages", headers=BOB_ACME)

    assert package_catalog.status_code == 200
    assert installed.status_code in {201, 409}
    assert visible_to_default.status_code == 200
    assert cross_tenant_probe.status_code == 404
    assert visible_to_acme.status_code == 200
    assert any(package["name"] == "enterprise_access_risk" for package in package_catalog.json()["packages"])
    if installed.status_code == 201:
        assert installed.json()["tenant_key"] == "default"
        assert installed.json()["package_name"] == "enterprise_access_risk"
    assert [item["package_name"] for item in visible_to_default.json()["installed"]] == ["enterprise_access_risk"]
    assert visible_to_acme.json()["installed"] == []


def test_tenant_package_install_requires_tenant_admin() -> None:
    response = client.post(
        "/platform/tenants/default/packages/enterprise_access_risk/install",
        headers=ALICE,
    )

    assert response.status_code == 403


def test_tenant_header_requires_actor_membership() -> None:
    with SessionLocal() as db:
        if db.get(TenantModel, "spoofed") is None:
            db.add(TenantModel(key="spoofed", display_name="Spoofed"))
            db.commit()

    response = client.get(
        "/platform/tenants/spoofed/packages",
        headers={"X-Actor-Id": "bob", "X-Tenant-Id": "spoofed"},
    )

    assert response.status_code == 403


def test_tenant_ontology_catalog_only_exposes_installed_packages() -> None:
    with SessionLocal() as db:
        if db.get(TenantModel, "catalog-acme") is None:
            db.add(TenantModel(key="catalog-acme", display_name="Catalog Acme"))
            db.commit()
    _ensure_tenant_membership("catalog-acme")
    bob_catalog_acme = {"X-Actor-Id": "bob", "X-Tenant-Id": "catalog-acme"}

    install = client.post(
        "/platform/tenants/default/packages/enterprise_access_risk/install",
        headers=BOB,
    )
    default_types = client.get("/platform/tenants/default/ontology/object-types", headers=BOB)
    default_actions = client.get("/platform/tenants/default/ontology/action-types", headers=BOB)
    acme_types = client.get("/platform/tenants/catalog-acme/ontology/object-types", headers=bob_catalog_acme)
    cross_tenant = client.get("/platform/tenants/default/ontology/object-types", headers=bob_catalog_acme)

    assert install.status_code in {201, 409}
    assert default_types.status_code == 200
    assert default_actions.status_code == 200
    assert acme_types.status_code == 200
    assert cross_tenant.status_code == 404
    assert {"Person", "Asset", "RiskFinding"} <= {item["key"] for item in default_types.json()["object_types"]}
    assert "asset.revoke_access" in {item["key"] for item in default_actions.json()["action_types"]}
    assert acme_types.json()["object_types"] == []


def test_objectsets_and_object_detail_are_scoped_to_actor_tenant() -> None:
    with SessionLocal() as db:
        if db.get(TenantModel, "data-acme") is None:
            db.add(TenantModel(key="data-acme", display_name="Data Acme"))
            db.commit()
    _ensure_tenant_membership("data-acme")
    bob_data_acme = {"X-Actor-Id": "bob", "X-Tenant-Id": "data-acme"}

    install = client.post(
        "/platform/tenants/data-acme/packages/enterprise_access_risk/install",
        headers=bob_data_acme,
    )
    default_people = client.post("/objectsets/query", json={"base_type": "Person", "pipeline": []}, headers=BOB)
    acme_people = client.post("/objectsets/query", json={"base_type": "Person", "pipeline": []}, headers=bob_data_acme)
    acme_direct = client.get("/objects/ri.person.zhangwei", headers=bob_data_acme)
    acme_action = client.post(
        "/actions/risk.mark_false_positive/invoke",
        json={"input": {"finding_rid": "ri.riskfinding.rf1"}},
        headers=bob_data_acme,
    )

    assert install.status_code in {201, 409}
    assert default_people.status_code == 200
    assert acme_people.status_code == 200
    assert {item["rid"] for item in default_people.json()["objects"]} >= {"ri.person.zhangwei"}
    assert acme_people.json()["objects"] == []
    assert acme_direct.status_code == 404
    assert acme_action.json()["status"] == "denied"


def test_uninstalled_package_blocks_legacy_catalog_tools_and_actions() -> None:
    with SessionLocal() as db:
        if db.get(TenantModel, "package-gap") is None:
            db.add(TenantModel(key="package-gap", display_name="Package Gap"))
        if db.get(TenantMembershipModel, {"tenant_key": "package-gap", "actor_id": "bob"}) is None:
            db.add(
                TenantMembershipModel(
                    tenant_key="package-gap",
                    actor_id="bob",
                    roles=["security-admin", "admin"],
                )
            )
        if db.get(ObjectModel, "ri.riskfinding.package_gap") is None:
            db.add(
                ObjectModel(
                    rid="ri.riskfinding.package_gap",
                    tenant_key="package-gap",
                    type="RiskFinding",
                    primary_key={"id": "package-gap"},
                    properties={"severity": "high", "status": "open"},
                    security={"classification": "internal"},
                )
            )
        db.commit()
    bob_package_gap = {"X-Actor-Id": "bob", "X-Tenant-Id": "package-gap"}

    object_types = client.get("/ontology/object-types", headers=bob_package_gap)
    action_types = client.get("/ontology/action-types", headers=bob_package_gap)
    objectset = client.post(
        "/objectsets/query", json={"base_type": "RiskFinding", "pipeline": []}, headers=bob_package_gap
    )
    workbench = client.get("/workbench/objects?object_type=RiskFinding", headers=bob_package_gap)
    tools = client.get("/ai/tools", headers=bob_package_gap)
    action = client.post(
        "/actions/risk.mark_false_positive/invoke",
        json={"input": {"finding_rid": "ri.riskfinding.package_gap"}},
        headers=bob_package_gap,
    )

    assert object_types.status_code == 200
    assert action_types.status_code == 200
    assert object_types.json() == []
    assert "risk.mark_false_positive" not in {item["key"] for item in action_types.json()}
    assert objectset.json()["objects"] == []
    assert workbench.json()["objects"] == []
    assert workbench.json()["available_types"] == []
    assert "risk.mark_false_positive" not in {tool["key"] for tool in tools.json()["tools"]}
    assert action.status_code == 404


def test_projection_aggregates_do_not_cross_tenant_boundary() -> None:
    with SessionLocal() as db:
        if db.get(TenantModel, "projection-gap") is None:
            db.add(TenantModel(key="projection-gap", display_name="Projection Gap"))
        if db.get(ObjectModel, "ri.riskfinding.projection_gap") is None:
            db.add(
                ObjectModel(
                    rid="ri.riskfinding.projection_gap",
                    tenant_key="projection-gap",
                    type="RiskFinding",
                    primary_key={"id": "projection-gap"},
                    properties={"status": "tenant-leak"},
                    security={"classification": "internal"},
                )
            )
        outbox = OutboxModel(topic="test.projection", payload={})
        db.add(outbox)
        db.flush()
        projection = db.get(ObjectSearchProjectionModel, "ri.riskfinding.projection_gap")
        if projection is None:
            db.add(
                ObjectSearchProjectionModel(
                    rid="ri.riskfinding.projection_gap",
                    tenant_key="projection-gap",
                    type="RiskFinding",
                    primary_key={"id": "projection-gap"},
                    properties={"status": "tenant-leak"},
                    property_classifications={"status": "internal"},
                    security_tokens=["classification:internal"],
                    security_token_count=1,
                    security={"classification": "internal"},
                    deleted=False,
                    projected_outbox_id=outbox.id,
                )
            )
        db.commit()

    with SessionLocal() as db:
        aggregate = aggregate_property_counts(
            db,
            "RiskFinding",
            "status",
            USERS["bob"],
        )

    assert "tenant-leak" not in aggregate.buckets
