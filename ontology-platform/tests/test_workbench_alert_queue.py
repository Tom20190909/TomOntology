from sqlalchemy import select

from app.api.deps import USERS
from app.db import SessionLocal
from app.models import AlertEventModel, ObjectSetSubscriptionModel
from tests.test_smoke import ALICE, BOB, client


def test_workbench_alert_queue_lists_and_triages_owned_visible_alerts() -> None:
    with SessionLocal() as db:
        db.add(
            ObjectSetSubscriptionModel(
                key="bob.workbench.queue",
                display_name="Bob workbench queue",
                owner="bob",
                base_type="Asset",
                pipeline=[],
                actor=USERS["bob"].model_dump(),
            )
        )
        db.add(
            AlertEventModel(
                subscription_key="bob.workbench.queue",
                object_rid="ri.asset.crm",
                object_type="Asset",
                payload={"object_rid": "ri.asset.crm", "object_type": "Asset"},
            )
        )
        db.commit()
        alert = db.execute(
            select(AlertEventModel).where(AlertEventModel.subscription_key == "bob.workbench.queue")
        ).scalar_one()

    alice_queue = client.get("/workbench/alerts", headers=ALICE)
    alice_probe = client.post(f"/workbench/alerts/{alert.id}/triage", headers=ALICE)
    bob_queue = client.get("/workbench/alerts", headers=BOB)
    bob_triage = client.post(f"/workbench/alerts/{alert.id}/triage", headers=BOB)
    bob_queue_after = client.get("/workbench/alerts", headers=BOB)

    assert alice_queue.status_code == 200
    assert alice_probe.status_code == 404
    assert bob_queue.status_code == 200
    assert bob_triage.status_code == 200
    assert alice_queue.json()["alerts"] == []
    assert any(
        item["id"] == alert.id and item["object"]["rid"] == "ri.asset.crm" for item in bob_queue.json()["alerts"]
    )
    assert bob_triage.json()["status"] == "triaged"
    assert all(item["id"] != alert.id for item in bob_queue_after.json()["alerts"])


def test_workbench_alert_comments_are_scoped_to_visible_alerts() -> None:
    with SessionLocal() as db:
        db.add(
            ObjectSetSubscriptionModel(
                key="bob.workbench.comments",
                display_name="Bob workbench comments",
                owner="bob",
                base_type="Asset",
                pipeline=[],
                actor=USERS["bob"].model_dump(),
            )
        )
        db.add(
            AlertEventModel(
                subscription_key="bob.workbench.comments",
                object_rid="ri.asset.crm",
                object_type="Asset",
                payload={"object_rid": "ri.asset.crm", "object_type": "Asset"},
            )
        )
        db.commit()
        alert = db.execute(
            select(AlertEventModel).where(AlertEventModel.subscription_key == "bob.workbench.comments")
        ).scalar_one()

    bob_comment = client.post(
        f"/workbench/alerts/{alert.id}/comments",
        json={"body": "Investigating CRM access"},
        headers=BOB,
    )
    alice_comment = client.post(
        f"/workbench/alerts/{alert.id}/comments",
        json={"body": "probe"},
        headers=ALICE,
    )
    bob_comments = client.get(f"/workbench/alerts/{alert.id}/comments", headers=BOB)
    alice_comments = client.get(f"/workbench/alerts/{alert.id}/comments", headers=ALICE)

    assert bob_comment.status_code == 201
    assert alice_comment.status_code == 404
    assert bob_comments.status_code == 200
    assert alice_comments.status_code == 404
    assert bob_comments.json()["comments"] == [
        {
            "id": bob_comment.json()["id"],
            "author": "bob",
            "body": "Investigating CRM access",
            "alert_id": alert.id,
        }
    ]


def test_workbench_alert_report_exports_visible_context_and_comments() -> None:
    with SessionLocal() as db:
        db.add(
            ObjectSetSubscriptionModel(
                key="bob.workbench.report",
                display_name="Bob workbench report",
                owner="bob",
                base_type="Asset",
                pipeline=[],
                actor=USERS["bob"].model_dump(),
            )
        )
        db.add(
            AlertEventModel(
                subscription_key="bob.workbench.report",
                object_rid="ri.asset.crm",
                object_type="Asset",
                payload={"object_rid": "ri.asset.crm", "object_type": "Asset"},
            )
        )
        db.commit()
        alert = db.execute(
            select(AlertEventModel).where(AlertEventModel.subscription_key == "bob.workbench.report")
        ).scalar_one()

    comment = client.post(
        f"/workbench/alerts/{alert.id}/comments",
        json={"body": "Report evidence"},
        headers=BOB,
    )
    bob_report = client.get(f"/workbench/alerts/{alert.id}/report", headers=BOB)
    alice_report = client.get(f"/workbench/alerts/{alert.id}/report", headers=ALICE)

    assert comment.status_code == 201
    assert bob_report.status_code == 200
    assert alice_report.status_code == 404
    report = bob_report.json()
    assert report["alert"]["id"] == alert.id
    assert report["object"]["rid"] == "ri.asset.crm"
    assert report["comments"] == [
        {
            "id": comment.json()["id"],
            "author": "bob",
            "body": "Report evidence",
            "alert_id": alert.id,
        }
    ]
