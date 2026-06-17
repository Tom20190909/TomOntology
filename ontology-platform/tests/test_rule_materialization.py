from __future__ import annotations

from sqlalchemy import select

from app.api.deps import USERS
from app.core import policy
from app.db import SessionLocal
from app.models import AuditLogModel, LinkModel, ObjectModel
from app.schemas import Actor
from tests.test_smoke import ALICE, BOB, DAVE, client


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


def test_rule_action_materializes_high_risk_finding_with_rule_provenance() -> None:
    _ensure_project_x_dependency()
    rule_version = "access-risk.high-access.v1"

    response = client.post(
        "/actions/rule.evaluate_access_risk/invoke",
        json={"input": {"person_rid": "ri.person.zhangwei", "rule_version": rule_version}},
        headers=BOB,
    ).json()

    assert response["status"] == "applied"
    assert [edit["op"] for edit in response["edits"]] == ["create", "link"]
    finding_rid = response["edits"][0]["rid"]

    repeat = client.post(
        "/actions/rule.evaluate_access_risk/invoke",
        json={"input": {"person_rid": "ri.person.zhangwei", "rule_version": rule_version}},
        headers=BOB,
    ).json()

    with SessionLocal() as db:
        finding = db.get(ObjectModel, finding_rid)
        about_link = (
            db.execute(
                select(LinkModel).where(
                    LinkModel.from_rid == finding_rid,
                    LinkModel.link_type == "aboutPerson",
                    LinkModel.to_rid == "ri.person.zhangwei",
                )
            )
            .scalars()
            .one_or_none()
        )
        audit = db.get(AuditLogModel, response["audit_id"])

    assert repeat["status"] == "applied"
    assert repeat["edits"] == []
    assert finding is not None
    assert finding.type == "RiskFinding"
    assert finding.primary_key == {"rule": "access-risk.high-access", "person_rid": "ri.person.zhangwei"}
    assert finding.properties["severity"] == "high"
    assert finding.properties["status"] == "open"
    assert finding.provenance["kind"] == "rule_conclusion"
    assert finding.provenance["rule_key"] == "access-risk.high-access"
    assert finding.provenance["rule_version"] == rule_version
    assert finding.provenance["derived_property"] == "Person.riskScore"
    assert finding.provenance["risk_score"] >= 0.5
    assert finding.security == {"classification": "secret", "compartments": ["project-x"]}
    assert about_link is not None
    assert audit is not None
    assert audit.decision["function"] == {"key": "rule.access_risk.high_access", "version": "v1"}


def test_rule_action_does_not_materialize_low_risk_person() -> None:
    response = client.post(
        "/actions/rule.evaluate_access_risk/invoke",
        json={"input": {"person_rid": "ri.person.lina", "rule_version": "access-risk.low-risk.v1"}},
        headers=BOB,
    ).json()

    assert response["status"] == "applied"
    assert response["edits"] == []


def test_rule_action_respects_action_and_object_permissions() -> None:
    alice = client.post(
        "/actions/rule.evaluate_access_risk/invoke",
        json={"input": {"person_rid": "ri.person.zhangwei", "rule_version": "access-risk.denied.v1"}},
        headers=ALICE,
    ).json()
    dave = client.post(
        "/actions/rule.evaluate_access_risk/invoke",
        json={"input": {"person_rid": "ri.person.zhangwei", "rule_version": "access-risk.compartment.v1"}},
        headers=DAVE,
    ).json()

    assert alice["status"] == "denied"
    assert dave["status"] == "denied"
    assert dave["reason"] == "actor is not authorized for action target"


def test_rule_action_requires_dependency_and_created_object_grants(monkeypatch) -> None:
    _ensure_project_x_dependency()
    monkeypatch.setitem(
        USERS,
        "nora",
        Actor(id="nora", roles=["rule-person-only"], clearance="secret", compartments=["project-x"]),
    )
    monkeypatch.setitem(policy.ROLE_OBJECT_GRANTS, "rule-person-only", {"Person"})
    monkeypatch.setitem(policy.ROLE_ACTION_GRANTS, "rule-person-only", {"rule.evaluate_access_risk"})
    missing_dependency_grant = client.post(
        "/actions/rule.evaluate_access_risk/invoke",
        json={"input": {"person_rid": "ri.person.zhangwei", "rule_version": "access-risk.auth.dependency.v1"}},
        headers={"X-Actor-Id": "nora"},
    ).json()

    monkeypatch.setitem(
        USERS,
        "oscar",
        Actor(id="oscar", roles=["rule-no-riskfinding"], clearance="secret", compartments=["project-x"]),
    )
    monkeypatch.setitem(policy.ROLE_OBJECT_GRANTS, "rule-no-riskfinding", {"Person", "Asset"})
    monkeypatch.setitem(policy.ROLE_ACTION_GRANTS, "rule-no-riskfinding", {"rule.evaluate_access_risk"})
    missing_create_grant = client.post(
        "/actions/rule.evaluate_access_risk/invoke",
        json={"input": {"person_rid": "ri.person.zhangwei", "rule_version": "access-risk.auth.create.v1"}},
        headers={"X-Actor-Id": "oscar"},
    ).json()

    assert missing_dependency_grant["status"] == "denied"
    assert missing_dependency_grant["edits"] == []
    assert missing_dependency_grant["reason"] == "actor is not authorized for action target"
    assert missing_create_grant["status"] == "denied"
    assert missing_create_grant["edits"] == []
    assert missing_create_grant["reason"] == "actor is not authorized for action target"
