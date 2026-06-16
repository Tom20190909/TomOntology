from __future__ import annotations

import json

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.config import settings
from app.db import SessionLocal, init_db
from app.ingest import rest_connector
from app.main import app
from app.models import OutboxModel, RawBatchModel, RawRowModel
from app.seed.access_risk import seed

init_db()
with SessionLocal() as _db:
    seed(_db)

client = TestClient(app)
ALICE = {"X-Actor-Id": "alice"}
BOB = {"X-Actor-Id": "bob"}


class _FakeResponse:
    def __init__(self, payload: object):
        self._payload = payload

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def read(self) -> bytes:
        return json.dumps(self._payload).encode("utf-8")


class _RedirectResponse:
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def geturl(self) -> str:
        return "http://169.254.169.254/latest"

    def read(self) -> bytes:
        return b'[{"id": "metadata"}]'


def test_admin_can_pull_registered_rest_source_to_raw_landing(monkeypatch) -> None:
    monkeypatch.setattr(settings, "rest_allowed_hosts", "api.example.test")
    calls = []

    def fake_urlopen(request, timeout):
        calls.append((request.full_url, timeout))
        if len(calls) == 1:
            return _FakeResponse({"items": [{"asset_id": "A-1", "name": "CRM"}, {"asset_id": "A-2", "name": "Wiki"}]})
        return _FakeResponse({"items": [{"asset_id": "A-2", "name": "Wiki"}, {"asset_id": "A-1", "name": "CRM"}]})

    monkeypatch.setattr(rest_connector, "urlopen", fake_urlopen)
    source_key = "asset.rest.assets"
    created = client.post(
        "/sources",
        json={
            "key": source_key,
            "kind": "rest",
            "display_name": "Asset REST",
            "config": {"endpoint": "https://api.example.test/assets", "data_path": "items", "row_identity": "asset_id"},
        },
        headers=BOB,
    )
    assert created.status_code == 201

    pulled = client.post(f"/sources/{source_key}/pull", headers=BOB)

    assert pulled.status_code == 201
    body = pulled.json()
    assert body["source_key"] == source_key
    assert body["row_count"] == 2
    assert body["provenance"]["connector"] == "rest"
    assert body["provenance"]["endpoint_host"] == "api.example.test"
    assert body["provenance"]["data_path"] == "items"
    assert calls == [("https://api.example.test/assets", 30)]

    with SessionLocal() as db:
        rows = db.execute(select(RawRowModel).where(RawRowModel.batch_key == body["key"])).scalars().all()
        outbox_count_after_pull = len(db.execute(select(OutboxModel.id)).all())
        raw_row_count_after_pull = len(db.execute(select(RawRowModel.id)).all())

    assert [row.data for row in rows] == [{"asset_id": "A-1", "name": "CRM"}, {"asset_id": "A-2", "name": "Wiki"}]

    repeated = client.post(f"/sources/{source_key}/pull", headers=BOB)
    assert repeated.status_code == 200
    assert repeated.json()["key"] == body["key"]
    assert calls == [("https://api.example.test/assets", 30), ("https://api.example.test/assets", 30)]
    with SessionLocal() as db:
        assert len(db.execute(select(RawBatchModel).where(RawBatchModel.source_key == source_key)).scalars().all()) == 1
        assert len(db.execute(select(RawRowModel.id)).all()) == raw_row_count_after_pull
        assert len(db.execute(select(OutboxModel.id)).all()) == outbox_count_after_pull


def test_rest_pull_requires_admin_and_allowed_host(monkeypatch) -> None:
    monkeypatch.setattr(settings, "rest_allowed_hosts", "api.example.test")
    assert client.post("/sources/missing.rest.for.alice/pull", headers=ALICE).status_code == 403

    source_key = "asset.rest.blocked"
    created = client.post(
        "/sources",
        json={
            "key": source_key,
            "kind": "rest",
            "display_name": "Blocked REST",
            "config": {"endpoint": "https://metadata.internal/latest"},
        },
        headers=BOB,
    )
    assert created.status_code == 201

    response = client.post(f"/sources/{source_key}/pull", headers=BOB)

    assert response.status_code == 403


def test_rest_pull_rejects_redirect_to_unapproved_host(monkeypatch) -> None:
    monkeypatch.setattr(settings, "rest_allowed_hosts", "api.example.test")
    monkeypatch.setattr(rest_connector, "urlopen", lambda request, timeout: _RedirectResponse())
    source_key = "asset.rest.redirect"
    created = client.post(
        "/sources",
        json={
            "key": source_key,
            "kind": "rest",
            "display_name": "Redirect REST",
            "config": {"endpoint": "https://api.example.test/redirect"},
        },
        headers=BOB,
    )
    assert created.status_code == 201

    response = client.post(f"/sources/{source_key}/pull", headers=BOB)

    assert response.status_code == 403


def test_rest_pull_requires_https(monkeypatch) -> None:
    monkeypatch.setattr(settings, "rest_allowed_hosts", "api.example.test")
    source_key = "asset.rest.http"
    created = client.post(
        "/sources",
        json={
            "key": source_key,
            "kind": "rest",
            "display_name": "HTTP REST",
            "config": {"endpoint": "http://api.example.test/assets"},
        },
        headers=BOB,
    )
    assert created.status_code == 201

    response = client.post(f"/sources/{source_key}/pull", headers=BOB)

    assert response.status_code == 422


def test_rest_pull_requires_unique_row_identity(monkeypatch) -> None:
    monkeypatch.setattr(settings, "rest_allowed_hosts", "api.example.test")
    monkeypatch.setattr(rest_connector, "urlopen", lambda request, timeout: _FakeResponse([{"id": "A-1"}]))
    missing_identity_source = "asset.rest.no.identity"
    assert (
        client.post(
            "/sources",
            json={
                "key": missing_identity_source,
                "kind": "rest",
                "display_name": "No Identity REST",
                "config": {"endpoint": "https://api.example.test/no-identity"},
            },
            headers=BOB,
        ).status_code
        == 201
    )
    assert client.post(f"/sources/{missing_identity_source}/pull", headers=BOB).status_code == 422

    duplicate_identity_source = "asset.rest.duplicate.identity"
    assert (
        client.post(
            "/sources",
            json={
                "key": duplicate_identity_source,
                "kind": "rest",
                "display_name": "Duplicate Identity REST",
                "config": {"endpoint": "https://api.example.test/duplicate", "row_identity": "id"},
            },
            headers=BOB,
        ).status_code
        == 201
    )
    monkeypatch.setattr(
        rest_connector,
        "urlopen",
        lambda request, timeout: _FakeResponse([{"id": "A-1"}, {"id": "A-1"}]),
    )
    assert client.post(f"/sources/{duplicate_identity_source}/pull", headers=BOB).status_code == 422
