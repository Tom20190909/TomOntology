from __future__ import annotations

import datetime as dt
import uuid

import pytest
from sqlalchemy import select

from app.db import SessionLocal, init_db
from app.models import GraphLinkProjectionModel, ObjectModel, OutboxModel
from app.seed.access_risk import seed
from tests.test_smoke import BOB, client

init_db()
with SessionLocal() as _db:
    seed(_db)


def _ensure_projected_edge(from_rid: str, link_type: str, to_rid: str, email: str) -> None:
    with SessionLocal() as db:
        if db.get(ObjectModel, from_rid) is None:
            db.add(
                ObjectModel(
                    rid=from_rid,
                    type="Person",
                    primary_key={"employee_id": from_rid},
                    properties={"email": email, "status": "active"},
                    security={"classification": "internal"},
                    provenance={"test": "graph_traversal"},
                )
            )
        outbox = OutboxModel(topic="test.graph.traversal", payload={"test": "projected-edge"})
        db.add(outbox)
        db.flush()
        existing = (
            db.execute(
                select(GraphLinkProjectionModel).where(
                    GraphLinkProjectionModel.from_rid == from_rid,
                    GraphLinkProjectionModel.link_type == link_type,
                    GraphLinkProjectionModel.to_rid == to_rid,
                )
            )
            .scalars()
            .one_or_none()
        )
        if existing is None:
            db.add(
                GraphLinkProjectionModel(
                    tenant_key="default",
                    from_rid=from_rid,
                    link_type=link_type,
                    to_rid=to_rid,
                    deleted=False,
                    projected_outbox_id=outbox.id,
                    projected_at=dt.datetime.now(dt.UTC),
                )
            )
        else:
            existing.deleted = False
            existing.projected_outbox_id = outbox.id
            existing.projected_at = dt.datetime.now(dt.UTC)
        db.commit()


def test_objectset_traversal_uses_graph_projection_with_plan_evidence(monkeypatch: pytest.MonkeyPatch) -> None:
    person_rid = f"ri.person.graph_traversal.{uuid.uuid4().hex[:8]}"
    email = f"graph-traversal-{uuid.uuid4().hex[:8]}@example.test"
    _ensure_projected_edge(person_rid, "accessedAsset", "ri.asset.crm", email)

    def fail_raw_link_traversal(*_args: object, **_kwargs: object) -> dict[str, list[str]]:
        raise AssertionError("ObjectSet traversal must use graph projection, not obj_link fan-out")

    monkeypatch.setattr("app.core.objectset._links_of", fail_raw_link_traversal)

    body = {
        "base_type": "Person",
        "pipeline": [
            {"op": "filter", "args": {"property": "email", "operator": "eq", "value": email}},
            {"op": "searchAround", "args": {"linkType": "accessedAsset", "requestId": uuid.uuid4().hex}},
        ],
    }
    response = client.post("/objectsets/query", json=body, headers=BOB)

    assert response.status_code == 200
    payload = response.json()
    assert {item["rid"] for item in payload["objects"]} >= {"ri.asset.crm"}
    traversal = payload["plan"]["traversals"][0]
    assert traversal["source"] == "graph_link_projection"
    assert traversal["link_type"] == "accessedAsset"
    assert traversal["projection_lag_seconds"] >= 0
    assert traversal["input_count"] == 1
    assert traversal["edge_count"] >= 1
    assert traversal["visible_count"] >= 1
