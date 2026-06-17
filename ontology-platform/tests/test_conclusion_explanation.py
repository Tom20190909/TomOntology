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


def _materialize_finding(rule_version: str) -> str:
    _ensure_project_x_dependency()
    response = client.post(
        "/actions/rule.evaluate_access_risk/invoke",
        json={"input": {"person_rid": "ri.person.zhangwei", "rule_version": rule_version}},
        headers=BOB,
    ).json()
    assert response["status"] == "applied"
    assert response["edits"]
    return response["edits"][0]["rid"]


def test_rule_conclusion_explanation_returns_rule_and_dependency_chain() -> None:
    finding_rid = _materialize_finding("access-risk.explain.full.v1")

    response = client.get(f"/objects/{finding_rid}/explanation", headers=BOB)
    dave = client.get(f"/objects/{finding_rid}/explanation", headers=DAVE)

    assert response.status_code == 200
    body = response.json()
    assert body["rid"] == finding_rid
    assert body["kind"] == "rule_conclusion"
    assert body["rule"] == {"key": "access-risk.high-access", "version": "access-risk.explain.full.v1"}
    assert body["derived_input"]["property"] == "Person.riskScore"
    assert body["derived_input"]["risk_score"] >= 0.5
    assert body["derived_input"]["threshold"] == 0.5
    assert body["evaluated_at"] is not None
    assert body["has_hidden_dependencies"] is False
    assert any(fact["to_rid"] == "ri.asset.vault" for fact in body["dependency_facts"])
    assert dave.status_code == 403


def test_rule_conclusion_explanation_redacts_unauthorized_dependency_facts(monkeypatch) -> None:
    finding_rid = _materialize_finding("access-risk.explain.hidden.v1")
    monkeypatch.setitem(
        USERS,
        "riley",
        Actor(id="riley", roles=["risk-only"], clearance="secret", compartments=["project-x"]),
    )
    monkeypatch.setitem(policy.ROLE_OBJECT_GRANTS, "risk-only", {"RiskFinding"})

    response = client.get(f"/objects/{finding_rid}/explanation", headers={"X-Actor-Id": "riley"})

    assert response.status_code == 200
    body = response.json()
    assert body["has_hidden_dependencies"] is True
    assert body["dependency_facts"] == []
    assert "ri.asset" not in str(body)


def test_rule_conclusion_object_reads_do_not_leak_hidden_dependency_provenance(monkeypatch) -> None:
    finding_rid = _materialize_finding("access-risk.object.provenance.hidden.v1")
    monkeypatch.setitem(
        USERS,
        "riley",
        Actor(id="riley", roles=["risk-only"], clearance="secret", compartments=["project-x"]),
    )
    monkeypatch.setitem(policy.ROLE_OBJECT_GRANTS, "risk-only", {"RiskFinding"})

    obj = client.get(f"/objects/{finding_rid}", headers={"X-Actor-Id": "riley"})
    objectset = client.post(
        "/objectsets/query",
        json={
            "base_type": "RiskFinding",
            "pipeline": [{"op": "filter", "args": {"property": "status", "operator": "eq", "value": "open"}}],
        },
        headers={"X-Actor-Id": "riley"},
    )

    assert obj.status_code == 200
    assert "dependency_facts" not in str(obj.json()["provenance"])
    assert "ri.asset" not in str(obj.json())
    returned = [item for item in objectset.json()["objects"] if item["rid"] == finding_rid]
    assert len(returned) == 1
    assert "dependency_facts" not in str(returned[0]["provenance"])
    assert "ri.asset" not in str(returned[0])
