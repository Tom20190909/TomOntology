import uuid

from app.core import edit_engine
from app.core import edits as E
from app.db import SessionLocal
from tests.test_smoke import ALICE, BOB, client


def test_workbench_saved_objectset_create_list_and_reopen_under_actor_policy() -> None:
    key = f"alice.visible.assets.{uuid.uuid4().hex}"
    payload = {
        "key": key,
        "display_name": "Alice visible assets",
        "base_type": "Asset",
        "pipeline": [],
    }

    created = client.post("/workbench/objectsets", json=payload, headers=ALICE)
    reopened = client.get(f"/workbench/objectsets/{key}", headers=ALICE)
    listed = client.get("/workbench/objectsets", headers=ALICE)
    bob = client.get(f"/workbench/objectsets/{key}", headers=BOB)

    assert created.status_code == 201
    assert reopened.status_code == 200
    assert listed.status_code == 200
    assert bob.status_code == 404
    assert created.json()["key"] == key
    assert created.json()["owner"] == "alice"
    assert {obj["properties"]["name"] for obj in created.json()["result"]["objects"]} == {"Internal Wiki"}
    assert {obj["properties"]["name"] for obj in reopened.json()["result"]["objects"]} == {"Internal Wiki"}
    assert any(item["key"] == key for item in listed.json()["objectsets"])


def test_workbench_saved_objectset_share_reopens_under_recipient_policy() -> None:
    key = f"alice.shared.assets.{uuid.uuid4().hex}"
    create_payload = {
        "key": key,
        "display_name": "Alice shared assets",
        "base_type": "Asset",
        "pipeline": [],
    }

    assert client.post("/workbench/objectsets", json=create_payload, headers=ALICE).status_code == 201
    shared = client.post(f"/workbench/objectsets/{key}/share", json={"shared_with": ["bob"]}, headers=ALICE)
    bob_reopened = client.get(f"/workbench/objectsets/{key}", headers=BOB)
    bob_listed = client.get("/workbench/objectsets", headers=BOB)
    bob_reshare = client.post(f"/workbench/objectsets/{key}/share", json={"shared_with": []}, headers=BOB)

    assert shared.status_code == 200
    assert shared.json()["shared_with"] == ["bob"]
    assert bob_reopened.status_code == 200
    assert bob_listed.status_code == 200
    assert bob_reshare.status_code == 404
    bob_names = {obj["properties"]["name"] for obj in bob_reopened.json()["result"]["objects"]}
    assert {"CRM Prod", "Secret Vault", "Internal Wiki"} <= bob_names
    assert any(item["key"] == key for item in bob_listed.json()["objectsets"])


def test_workbench_objectset_keys_do_not_leak_across_owners() -> None:
    key = f"shared.key.{uuid.uuid4().hex}"
    payload = {
        "key": key,
        "display_name": "Owner-scoped key",
        "base_type": "Asset",
        "pipeline": [],
    }

    alice_created = client.post("/workbench/objectsets", json=payload, headers=ALICE)
    bob_created = client.post("/workbench/objectsets", json=payload, headers=BOB)
    bob_share_probe = client.post(f"/workbench/objectsets/{key}/share", json={"shared_with": []}, headers=BOB)

    assert alice_created.status_code == 201
    assert bob_created.status_code == 201
    assert bob_share_probe.status_code == 200


def test_workbench_share_does_not_reveal_unshared_foreign_key() -> None:
    key = f"alice.private.{uuid.uuid4().hex}"
    payload = {
        "key": key,
        "display_name": "Alice private set",
        "base_type": "Asset",
        "pipeline": [],
    }

    assert client.post("/workbench/objectsets", json=payload, headers=ALICE).status_code == 201
    bob_share_probe = client.post(f"/workbench/objectsets/{key}/share", json={"shared_with": []}, headers=BOB)
    missing_share_probe = client.post(
        f"/workbench/objectsets/{key}.missing/share",
        json={"shared_with": []},
        headers=BOB,
    )

    assert bob_share_probe.status_code == 404
    assert missing_share_probe.status_code == 404


def test_workbench_saved_objectset_batch_action_preview_is_controlled() -> None:
    status = f"batch-open-{uuid.uuid4().hex}"
    finding_rid = f"ri.riskfinding.batch.{uuid.uuid4().hex}"
    key = f"bob.batch.findings.{uuid.uuid4().hex}"
    with SessionLocal() as db:
        edit_engine.apply(
            db,
            [
                E.create(
                    "RiskFinding",
                    rid=finding_rid,
                    primary_key={"batch": finding_rid},
                    properties={"severity": "medium", "status": status, "reason": "batch action preview"},
                    security={"classification": "internal"},
                )
            ],
            actor="bob",
            action_key="test.workbench.batch.fixture",
            idempotency_key=f"test-workbench-batch-{finding_rid}",
        )
        db.commit()
    create_payload = {
        "key": key,
        "display_name": "Bob batch findings",
        "base_type": "RiskFinding",
        "pipeline": [{"op": "filter", "args": {"property": "status", "operator": "eq", "value": status}}],
    }

    assert client.post("/workbench/objectsets", json=create_payload, headers=BOB).status_code == 201
    preview = client.post(
        f"/workbench/objectsets/{key}/batch-actions/risk.mark_false_positive/preview",
        json={"purpose": "workbench_batch_action"},
        headers=BOB,
    )
    finding_after_preview = client.get(f"/objects/{finding_rid}", headers=BOB).json()

    assert preview.status_code == 200
    body = preview.json()
    assert body["count"] == 1
    assert body["results"][0]["rid"] == finding_rid
    assert body["results"][0]["action"]["status"] == "simulated"
    assert finding_after_preview["properties"]["status"] == status
