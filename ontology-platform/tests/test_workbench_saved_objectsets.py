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
