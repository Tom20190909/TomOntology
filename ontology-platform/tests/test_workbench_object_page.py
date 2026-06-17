from sqlalchemy import select

from app.core import edit_engine
from app.core.edits import modify
from app.db import SessionLocal
from app.models import LinkModel
from tests.test_smoke import ALICE, BOB, client


def test_workbench_object_page_returns_policy_safe_context() -> None:
    with SessionLocal() as db:
        link = db.execute(
            select(LinkModel).where(
                LinkModel.link_type == "accessedAsset",
                LinkModel.from_rid == "ri.person.zhangwei",
                LinkModel.to_rid == "ri.asset.crm",
            )
        ).scalar_one_or_none()
        if link is None:
            db.add(
                LinkModel(
                    link_type="accessedAsset",
                    from_rid="ri.person.zhangwei",
                    to_rid="ri.asset.crm",
                )
            )
            db.commit()
        edit_engine.apply(
            db,
            [modify("ri.asset.crm", "owner", "platform-security")],
            actor="test",
            action_key="test.workbench.history",
            idempotency_key="test-workbench-object-page-history",
        )
        db.commit()

    alice_response = client.get("/workbench/objects/ri.person.zhangwei", headers=ALICE)
    response = client.get("/workbench/objects/ri.asset.crm", headers=BOB)

    assert alice_response.status_code == 200
    alice_body = alice_response.json()
    assert "salaryBand" not in alice_body["object"]["properties"]
    assert "riskScore" not in alice_body["object"]["properties"]
    assert alice_body["relationships"]["outgoing"].get("accessedAsset", []) == []
    assert any(action["key"] == "access.request_review" for action in alice_body["actions"])
    assert response.status_code == 200
    body = response.json()
    assert body["object"]["rid"] == "ri.asset.crm"
    assert body["object"]["properties"]["name"] == "CRM Prod"
    assert any(action["key"] == "asset.revoke_access" for action in body["actions"])
    assert any(related["rid"] == "ri.person.zhangwei" for related in body["relationships"]["incoming"]["accessedAsset"])
    assert any(event["action"] == "test.workbench.history" for event in body["recent_activity"])
