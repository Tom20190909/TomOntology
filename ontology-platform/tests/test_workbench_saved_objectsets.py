import uuid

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
    assert bob_reshare.status_code == 403
    bob_names = {obj["properties"]["name"] for obj in bob_reopened.json()["result"]["objects"]}
    assert {"CRM Prod", "Secret Vault", "Internal Wiki"} <= bob_names
    assert any(item["key"] == key for item in bob_listed.json()["objectsets"])
