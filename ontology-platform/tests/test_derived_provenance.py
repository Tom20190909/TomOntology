from __future__ import annotations

from sqlalchemy import select

from app.api.deps import USERS
from app.core import policy
from app.db import SessionLocal
from app.models import LinkModel
from app.schemas import Actor
from tests.test_smoke import BOB, DAVE, client


def _ensure_project_x_dependency() -> None:
    with SessionLocal() as db:
        existing = (
            db.execute(
                select(LinkModel)
                .where(
                    LinkModel.from_rid == "ri.person.zhangwei",
                    LinkModel.link_type == "accessedAsset",
                    LinkModel.to_rid == "ri.asset.vault",
                )
                .limit(1)
            )
            .scalars()
            .first()
        )
        if existing is None:
            db.add(LinkModel(from_rid="ri.person.zhangwei", link_type="accessedAsset", to_rid="ri.asset.vault"))
            db.commit()


def test_derived_property_provenance_explains_rule_version_and_dependencies() -> None:
    _ensure_project_x_dependency()

    response = client.get("/objects/ri.person.zhangwei/properties/riskScore/provenance", headers=BOB)

    assert response.status_code == 200
    body = response.json()
    assert body["kind"] == "derived"
    assert body["rid"] == "ri.person.zhangwei"
    assert body["property"] == "riskScore"
    assert body["derived"]["function"] == "Person.riskScore"
    assert body["derived"]["rule_version"] == "Person.riskScore.v1"
    assert body["derived"]["classification"] == "secret"
    assert body["derived"]["compartments"] == ["project-x"]
    assert body["derived"]["evaluated_at"] is not None
    assert any(
        fact["type"] == "link"
        and fact["from_rid"] == "ri.person.zhangwei"
        and fact["link_type"] == "accessedAsset"
        and fact["to_rid"] == "ri.asset.vault"
        for fact in body["derived"]["dependency_facts"]
    )


def test_derived_property_markings_include_dependency_compartments() -> None:
    _ensure_project_x_dependency()

    bob = client.get("/objects/ri.person.zhangwei", headers=BOB).json()
    dave = client.get("/objects/ri.person.zhangwei", headers=DAVE).json()
    objectset = client.post("/objectsets/query", json={"base_type": "Person", "pipeline": []}, headers=DAVE).json()
    dave_provenance = client.get("/objects/ri.person.zhangwei/properties/riskScore/provenance", headers=DAVE)
    dave_filter = client.post(
        "/objectsets/query",
        json={
            "base_type": "Person",
            "pipeline": [{"op": "filter", "args": {"property": "riskScore", "operator": "gt", "value": 0}}],
        },
        headers=DAVE,
    ).json()

    assert "riskScore" in bob["properties"]
    assert "riskScore" not in dave["properties"]
    assert "riskScore" not in dave["security"].get("derived_classifications", {})
    assert "riskScore" not in dave["security"].get("derived_markings", {})
    dave_person = next(obj for obj in objectset["objects"] if obj["rid"] == "ri.person.zhangwei")
    assert "riskScore" not in dave_person["security"].get("derived_classifications", {})
    assert "riskScore" not in dave_person["security"].get("derived_markings", {})
    assert "ri.person.zhangwei" not in {obj["rid"] for obj in dave_filter["objects"]}
    assert dave_provenance.status_code == 403


def test_derived_provenance_redacts_dependency_facts_without_dependency_grants(monkeypatch) -> None:
    _ensure_project_x_dependency()
    monkeypatch.setitem(
        USERS,
        "erin",
        Actor(id="erin", roles=["person-only"], clearance="secret", compartments=["project-x"]),
    )
    monkeypatch.setitem(policy.ROLE_OBJECT_GRANTS, "person-only", {"Person"})

    obj = client.get("/objects/ri.person.zhangwei", headers={"X-Actor-Id": "erin"}).json()
    provenance = client.get(
        "/objects/ri.person.zhangwei/properties/riskScore/provenance",
        headers={"X-Actor-Id": "erin"},
    )

    assert "riskScore" in obj["properties"]
    assert provenance.status_code == 200
    derived = provenance.json()["derived"]
    assert derived["has_hidden_dependencies"] is True
    assert derived["dependency_facts"] == []
    assert "ri.asset" not in str(derived)
