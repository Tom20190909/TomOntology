from __future__ import annotations

from tests.test_smoke import ALICE, BOB, client


def test_production_rejects_demo_actor_header(monkeypatch) -> None:
    monkeypatch.setattr("app.api.deps.settings.app_env", "production")

    response = client.post(
        "/objectsets/query",
        json={"base_type": "Asset", "pipeline": []},
        headers=BOB,
    )

    assert response.status_code == 501
    assert response.json()["detail"] == "production actor resolver is not configured"


def test_local_demo_actor_header_remains_available(monkeypatch) -> None:
    monkeypatch.setattr("app.api.deps.settings.app_env", "local")

    response = client.post(
        "/objectsets/query",
        json={"base_type": "Asset", "pipeline": []},
        headers=ALICE,
    )

    assert response.status_code == 200
