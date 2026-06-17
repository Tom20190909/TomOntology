from app.db import SessionLocal
from app.models import TenantModel
from tests.test_smoke import ALICE, BOB, client

BOB_ACME = {"X-Actor-Id": "bob", "X-Tenant-Id": "acme"}


def test_tenant_package_install_is_scoped_to_current_tenant() -> None:
    with SessionLocal() as db:
        if db.get(TenantModel, "acme") is None:
            db.add(TenantModel(key="acme", display_name="Acme"))
            db.commit()

    package_catalog = client.get("/platform/packages", headers=BOB)
    installed = client.post(
        "/platform/tenants/default/packages/enterprise_access_risk/install",
        headers=BOB,
    )
    visible_to_default = client.get("/platform/tenants/default/packages", headers=BOB)
    cross_tenant_probe = client.get("/platform/tenants/default/packages", headers=BOB_ACME)
    visible_to_acme = client.get("/platform/tenants/acme/packages", headers=BOB_ACME)

    assert package_catalog.status_code == 200
    assert installed.status_code == 201
    assert visible_to_default.status_code == 200
    assert cross_tenant_probe.status_code == 404
    assert visible_to_acme.status_code == 200
    assert any(package["name"] == "enterprise_access_risk" for package in package_catalog.json()["packages"])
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


def test_tenant_ontology_catalog_only_exposes_installed_packages() -> None:
    with SessionLocal() as db:
        if db.get(TenantModel, "catalog-acme") is None:
            db.add(TenantModel(key="catalog-acme", display_name="Catalog Acme"))
            db.commit()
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
