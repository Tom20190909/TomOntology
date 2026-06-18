from __future__ import annotations

import datetime as dt
import uuid

import pytest
from sqlalchemy import event, select

from app.api.deps import USERS
from app.api.routes import _visible_workbench_links
from app.db import SessionLocal, engine, init_db
from app.models import GraphLinkProjectionModel, ObjectModel, OutboxModel, ProjectionCheckpointModel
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
        checkpoint = db.get(ProjectionCheckpointModel, "graph_links")
        if checkpoint is None:
            checkpoint = ProjectionCheckpointModel(name="graph_links")
            db.add(checkpoint)
        checkpoint.lag_seconds = 0.0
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
    assert traversal["traversal_latency_ms"] >= 0
    assert traversal["latency_slo_ms"] > 0
    assert traversal["latency_slo_met"] is True
    assert traversal["input_count"] == 1
    assert traversal["edge_count"] >= 1
    assert traversal["visible_count"] >= 1
    assert traversal["blocked"] is False


def test_objectset_traversal_fails_closed_when_graph_projection_lag_exceeds_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    person_rid = f"ri.person.graph_traversal_stale.{uuid.uuid4().hex[:8]}"
    email = f"graph-traversal-stale-{uuid.uuid4().hex[:8]}@example.test"
    _ensure_projected_edge(person_rid, "accessedAsset", "ri.asset.crm", email)
    with SessionLocal() as db:
        checkpoint = db.get(ProjectionCheckpointModel, "graph_links")
        if checkpoint is None:
            checkpoint = ProjectionCheckpointModel(name="graph_links")
            db.add(checkpoint)
        checkpoint.lag_seconds = 9999.0
        db.commit()

    def fail_raw_link_traversal(*_args: object, **_kwargs: object) -> dict[str, list[str]]:
        raise AssertionError("stale graph projection must not fall back to obj_link")

    monkeypatch.setattr("app.core.objectset._links_of", fail_raw_link_traversal)

    body = {
        "base_type": "Person",
        "pipeline": [
            {"op": "filter", "args": {"property": "email", "operator": "eq", "value": email}},
            {"op": "searchAround", "args": {"linkType": "accessedAsset"}},
        ],
    }
    response = client.post("/objectsets/query", json=body, headers=BOB)

    assert response.status_code == 200
    payload = response.json()
    assert payload["objects"] == []
    traversal = payload["plan"]["traversals"][0]
    assert traversal["blocked"] is True
    assert traversal["block_reason"] == "projection_lag_exceeded"
    assert traversal["projection_lag_seconds"] == 9999.0
    assert traversal["projection_lag_limit_seconds"] > 0
    assert traversal["traversal_latency_ms"] >= 0


def test_objectset_traversal_applies_caller_fanout_gate() -> None:
    person_rid = f"ri.person.graph_traversal_fanout.{uuid.uuid4().hex[:8]}"
    email = f"graph-traversal-fanout-{uuid.uuid4().hex[:8]}@example.test"
    _ensure_projected_edge(person_rid, "accessedAsset", "ri.asset.crm", email)
    _ensure_projected_edge(person_rid, "accessedAsset", "ri.asset.wiki", email)

    body = {
        "base_type": "Person",
        "pipeline": [
            {"op": "filter", "args": {"property": "email", "operator": "eq", "value": email}},
            {"op": "searchAround", "args": {"linkType": "accessedAsset", "maxEdges": 1}},
        ],
    }
    response = client.post("/objectsets/query", json=body, headers=BOB)

    assert response.status_code == 200
    payload = response.json()
    traversal = payload["plan"]["traversals"][0]
    assert len(payload["objects"]) == 1
    assert traversal["edge_limit"] == 1
    assert traversal["edge_count"] == 1
    assert traversal["visible_count"] == 1
    assert traversal["truncated"] is True


def test_workbench_relationship_links_use_graph_projection_not_raw_links() -> None:
    person_rid = f"ri.person.graph_workbench.{uuid.uuid4().hex[:8]}"
    email = f"graph-workbench-{uuid.uuid4().hex[:8]}@example.test"
    _ensure_projected_edge(person_rid, "accessedAsset", "ri.asset.crm", email)
    statements: list[str] = []

    def capture_sql(_conn, _cursor, statement, _parameters, _context, _executemany) -> None:
        statements.append(str(statement))

    event.listen(engine, "before_cursor_execute", capture_sql)
    try:
        with SessionLocal() as db:
            outgoing = _visible_workbench_links(db, person_rid, USERS["bob"], "outgoing")
            incoming = _visible_workbench_links(db, "ri.asset.crm", USERS["bob"], "incoming")
    finally:
        event.remove(engine, "before_cursor_execute", capture_sql)

    assert any(link.to_rid == "ri.asset.crm" for link in outgoing)
    assert any(link.from_rid == person_rid for link in incoming)
    assert any("graph_link_projection" in statement for statement in statements)
    assert all("obj_link" not in statement for statement in statements)
