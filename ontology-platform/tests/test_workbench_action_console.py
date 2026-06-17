import uuid

from sqlalchemy import select

from app.api.deps import USERS
from app.db import SessionLocal
from app.models import AlertEventModel, LinkModel, ObjectSetSubscriptionModel
from tests.test_smoke import ALICE, BOB, client


def _ensure_zhangwei_crm_link() -> None:
    with SessionLocal() as db:
        link = db.execute(
            select(LinkModel).where(
                LinkModel.link_type == "accessedAsset",
                LinkModel.from_rid == "ri.person.zhangwei",
                LinkModel.to_rid == "ri.asset.crm",
            )
        ).scalar_one_or_none()
        if link is None:
            db.add(LinkModel(link_type="accessedAsset", from_rid="ri.person.zhangwei", to_rid="ri.asset.crm"))
            db.commit()


def test_action_console_previews_controlled_action_from_alert_context() -> None:
    _ensure_zhangwei_crm_link()
    subscription_key = f"bob.action-console.{uuid.uuid4().hex}"
    with SessionLocal() as db:
        db.add(
            ObjectSetSubscriptionModel(
                key=subscription_key,
                display_name="Bob action console",
                owner="bob",
                base_type="Asset",
                pipeline=[],
                actor=USERS["bob"].model_dump(),
            )
        )
        db.add(
            AlertEventModel(
                subscription_key=subscription_key,
                object_rid="ri.asset.crm",
                object_type="Asset",
                payload={"object_rid": "ri.asset.crm", "object_type": "Asset"},
            )
        )
        db.commit()
        alert = db.execute(
            select(AlertEventModel).where(AlertEventModel.subscription_key == subscription_key)
        ).scalar_one()

    payload = {
        "purpose": "workbench_action_console",
        "input_overrides": {"person_rid": "ri.person.zhangwei", "reason": "console preview"},
    }
    bob_preview = client.post(
        f"/workbench/action-console/alerts/{alert.id}/actions/asset.revoke_access/preview",
        json=payload,
        headers=BOB,
    )
    alice_preview = client.post(
        f"/workbench/action-console/alerts/{alert.id}/actions/asset.revoke_access/preview",
        json=payload,
        headers=ALICE,
    )
    zhangwei = client.get("/objects/ri.person.zhangwei", headers=BOB).json()

    assert bob_preview.status_code == 200
    assert alice_preview.status_code == 404
    body = bob_preview.json()
    assert body["alert"]["id"] == alert.id
    assert body["object"]["rid"] == "ri.asset.crm"
    assert body["action"]["status"] == "simulated"
    assert body["action"]["reason"].startswith("dry_run")
    assert "ri.asset.crm" in zhangwei["links"]["accessedAsset"]


def test_action_console_copilot_drafts_action_without_applying_edits() -> None:
    _ensure_zhangwei_crm_link()
    subscription_key = f"bob.action-console-copilot.{uuid.uuid4().hex}"
    with SessionLocal() as db:
        db.add(
            ObjectSetSubscriptionModel(
                key=subscription_key,
                display_name="Bob action console copilot",
                owner="bob",
                base_type="Asset",
                pipeline=[],
                actor=USERS["bob"].model_dump(),
            )
        )
        db.add(
            AlertEventModel(
                subscription_key=subscription_key,
                object_rid="ri.asset.crm",
                object_type="Asset",
                payload={"object_rid": "ri.asset.crm", "object_type": "Asset"},
            )
        )
        db.commit()
        alert = db.execute(
            select(AlertEventModel).where(AlertEventModel.subscription_key == subscription_key)
        ).scalar_one()

    payload = {
        "task": "Draft a CRM access revocation from the alert context",
        "autonomy_tier": "T1",
        "action_key": "asset.revoke_access",
        "input_overrides": {
            "person_rid": "ri.person.zhangwei",
            "reason": f"console copilot {uuid.uuid4().hex}",
        },
        "purpose": "workbench_action_console_copilot",
    }
    bob_copilot = client.post(f"/workbench/action-console/alerts/{alert.id}/copilot", json=payload, headers=BOB)
    alice_copilot = client.post(f"/workbench/action-console/alerts/{alert.id}/copilot", json=payload, headers=ALICE)
    zhangwei = client.get("/objects/ri.person.zhangwei", headers=BOB).json()

    assert bob_copilot.status_code == 200
    assert alice_copilot.status_code == 404
    body = bob_copilot.json()
    assert body["agent"]["status"] == "drafted"
    assert body["agent"]["approval_id"] is not None
    assert body["agent"]["action"]["status"] == "simulated"
    assert "ri.asset.crm" in zhangwei["links"]["accessedAsset"]


def test_action_console_rejects_visible_alert_without_action_permission() -> None:
    subscription_key = f"alice.action-console.{uuid.uuid4().hex}"
    with SessionLocal() as db:
        db.add(
            ObjectSetSubscriptionModel(
                key=subscription_key,
                display_name="Alice visible action console",
                owner="alice",
                base_type="Asset",
                pipeline=[],
                actor=USERS["alice"].model_dump(),
            )
        )
        db.add(
            AlertEventModel(
                subscription_key=subscription_key,
                object_rid="ri.asset.wiki",
                object_type="Asset",
                payload={"object_rid": "ri.asset.wiki", "object_type": "Asset"},
            )
        )
        db.commit()
        alert = db.execute(
            select(AlertEventModel).where(AlertEventModel.subscription_key == subscription_key)
        ).scalar_one()

    response = client.post(
        f"/workbench/action-console/alerts/{alert.id}/actions/asset.revoke_access/preview",
        json={"input_overrides": {"person_rid": "ri.person.lina", "reason": "not allowed"}},
        headers=ALICE,
    )

    assert response.status_code == 403


def test_action_console_rejects_action_target_type_mismatch() -> None:
    subscription_key = f"bob.action-console-risk.{uuid.uuid4().hex}"
    with SessionLocal() as db:
        db.add(
            ObjectSetSubscriptionModel(
                key=subscription_key,
                display_name="Bob risk action console",
                owner="bob",
                base_type="RiskFinding",
                pipeline=[],
                actor=USERS["bob"].model_dump(),
            )
        )
        db.add(
            AlertEventModel(
                subscription_key=subscription_key,
                object_rid="ri.riskfinding.rf1",
                object_type="RiskFinding",
                payload={"object_rid": "ri.riskfinding.rf1", "object_type": "RiskFinding"},
            )
        )
        db.commit()
        alert = db.execute(
            select(AlertEventModel).where(AlertEventModel.subscription_key == subscription_key)
        ).scalar_one()

    response = client.post(
        f"/workbench/action-console/alerts/{alert.id}/actions/asset.revoke_access/preview",
        json={"input_overrides": {"person_rid": "ri.person.zhangwei", "reason": "wrong target"}},
        headers=BOB,
    )

    assert response.status_code == 400
