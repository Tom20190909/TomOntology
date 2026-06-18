from __future__ import annotations

import datetime as dt
import uuid

import pytest
from sqlalchemy import event, select

from app.api.deps import USERS
from app.api.routes import _visible_workbench_links
from app.db import SessionLocal, engine, init_db
from app.models import GraphLinkProjectionModel, LinkModel, ObjectModel, OutboxModel, ProjectionCheckpointModel
from app.seed.access_risk import seed
from tests.test_smoke import BOB, client

init_db()
with SessionLocal() as _db:
    seed(_db)


def _graph_test_token() -> str:
    return uuid.uuid4().hex[:8].replace("b4", "c4")


def _sanitize_graph_test_people(db) -> None:
    for obj in db.execute(select(ObjectModel).where(ObjectModel.rid.like("ri.person.graph_%"))).scalars():
        obj.security = {"classification": "secret", "compartments": ["project-x"]}
        properties = dict(obj.properties or {})
        email = str(properties.get("email", ""))
        if "b4" in email.lower():
            properties["email"] = email.lower().replace("b4", "c4")
        obj.properties = properties


def _ensure_projected_edge(from_rid: str, link_type: str, to_rid: str, email: str) -> None:
    with SessionLocal() as db:
        _sanitize_graph_test_people(db)
        existing_person = db.get(ObjectModel, from_rid)
        if existing_person is None:
            db.add(
                ObjectModel(
                    rid=from_rid,
                    type="Person",
                    primary_key={"employee_id": from_rid},
                    properties={"email": email, "status": "active"},
                    security={"classification": "secret", "compartments": ["project-x"]},
                    provenance={"test": "graph_traversal"},
                )
            )
        else:
            existing_person.security = {"classification": "secret", "compartments": ["project-x"]}
        outbox = OutboxModel(topic="test.graph.traversal", payload={"test": "projected-edge"})
        db.add(outbox)
        db.flush()
        checkpoint = db.get(ProjectionCheckpointModel, "graph_links")
        if checkpoint is None:
            checkpoint = ProjectionCheckpointModel(name="graph_links")
            db.add(checkpoint)
        checkpoint.lag_seconds = 0.0
        checkpoint.last_outbox_id = max(checkpoint.last_outbox_id or 0, outbox.id)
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


def _mark_graph_checkpoint_caught_up() -> None:
    with SessionLocal() as db:
        head = db.execute(select(OutboxModel.id).order_by(OutboxModel.id.desc()).limit(1)).scalar_one_or_none() or 0
        checkpoint = db.get(ProjectionCheckpointModel, "graph_links")
        if checkpoint is None:
            checkpoint = ProjectionCheckpointModel(name="graph_links")
            db.add(checkpoint)
        checkpoint.last_outbox_id = head
        checkpoint.lag_seconds = 0.0
        db.commit()


def test_objectset_traversal_uses_graph_projection_with_plan_evidence(monkeypatch: pytest.MonkeyPatch) -> None:
    person_rid = f"ri.person.graph_traversal.{_graph_test_token()}"
    email = f"graph-traversal-{_graph_test_token()}@example.test"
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
    person_rid = f"ri.person.graph_traversal_stale.{_graph_test_token()}"
    email = f"graph-traversal-stale-{_graph_test_token()}@example.test"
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
    _mark_graph_checkpoint_caught_up()


def test_objectset_traversal_fails_closed_when_graph_checkpoint_is_missing() -> None:
    person_rid = f"ri.person.graph_traversal_missing_checkpoint.{_graph_test_token()}"
    email = f"graph-traversal-missing-checkpoint-{_graph_test_token()}@example.test"
    _ensure_projected_edge(person_rid, "accessedAsset", "ri.asset.crm", email)
    with SessionLocal() as db:
        checkpoint = db.get(ProjectionCheckpointModel, "graph_links")
        if checkpoint is not None:
            db.delete(checkpoint)
            db.commit()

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
    assert traversal["block_reason"] == "projection_checkpoint_missing"
    _mark_graph_checkpoint_caught_up()


def test_objectset_traversal_fails_closed_when_link_outbox_is_unprojected() -> None:
    person_rid = f"ri.person.graph_traversal_pending.{_graph_test_token()}"
    email = f"graph-traversal-pending-{_graph_test_token()}@example.test"
    _ensure_projected_edge(person_rid, "accessedAsset", "ri.asset.crm", email)
    with SessionLocal() as db:
        checkpoint = db.get(ProjectionCheckpointModel, "graph_links")
        assert checkpoint is not None
        checkpoint.lag_seconds = 0.0
        checkpoint_before = checkpoint.last_outbox_id
        pending = OutboxModel(
            topic="ontology.edits.applied",
            payload={
                "edits": [
                    {
                        "op": "link",
                        "from_rid": person_rid,
                        "link_type": "accessedAsset",
                        "to_rid": "ri.asset.wiki",
                    }
                ]
            },
        )
        db.add(pending)
        db.commit()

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
    assert traversal["block_reason"] == "projection_checkpoint_stale"
    assert traversal["checkpoint_last_outbox_id"] == checkpoint_before
    assert traversal["pending_graph_outbox_id"] > checkpoint_before
    _mark_graph_checkpoint_caught_up()


def test_objectset_traversal_applies_caller_fanout_gate() -> None:
    person_rid = f"ri.person.graph_traversal_fanout.{_graph_test_token()}"
    email = f"graph-traversal-fanout-{_graph_test_token()}@example.test"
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
    assert payload["objects"] == []
    assert traversal["edge_limit"] == 1
    assert traversal["edge_count"] == 1
    assert traversal["visible_count"] == 0
    assert traversal["truncated"] is True
    assert traversal["blocked"] is True
    assert traversal["block_reason"] == "fanout_limit_exceeded"


def test_workbench_relationship_links_use_graph_projection_not_raw_links() -> None:
    person_rid = f"ri.person.graph_workbench.{_graph_test_token()}"
    email = f"graph-workbench-{_graph_test_token()}@example.test"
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


def test_object_out_links_use_graph_projection_not_raw_links() -> None:
    person_rid = f"ri.person.graph_object_links.{_graph_test_token()}"
    email = f"graph-object-links-{_graph_test_token()}@example.test"
    _ensure_projected_edge(person_rid, "accessedAsset", "ri.asset.crm", email)
    statements: list[str] = []

    def capture_sql(_conn, _cursor, statement, _parameters, _context, _executemany) -> None:
        statements.append(str(statement))

    event.listen(engine, "before_cursor_execute", capture_sql)
    try:
        response = client.get(f"/objects/{person_rid}", headers=BOB)
    finally:
        event.remove(engine, "before_cursor_execute", capture_sql)

    assert response.status_code == 200
    assert response.json()["links"]["accessedAsset"] == ["ri.asset.crm"]
    assert any("graph_link_projection" in statement for statement in statements)
    assert not [
        statement
        for statement in statements
        if "obj_link.link_type" in statement and "obj_link.to_rid" in statement and "obj_link.from_rid" in statement
    ]


def test_seed_does_not_mutate_graph_checkpoint_after_objects_exist() -> None:
    with SessionLocal() as db:
        checkpoint = db.get(ProjectionCheckpointModel, "graph_links")
        if checkpoint is None:
            checkpoint = ProjectionCheckpointModel(name="graph_links", last_outbox_id=0, lag_seconds=17.0)
            db.add(checkpoint)
            db.flush()
        checkpoint.last_outbox_id = 7
        checkpoint.lag_seconds = 17.0
        guard = db.get(ObjectModel, "ri.asset.seed_checkpoint_guard")
        if guard is None:
            db.add(
                ObjectModel(
                    rid="ri.asset.seed_checkpoint_guard",
                    type="Asset",
                    primary_key={"system": "seed-checkpoint-guard"},
                    properties={"name": "Seed Checkpoint Guard"},
                    security={"classification": "secret", "compartments": ["project-x"]},
                )
            )
            db.add(
                LinkModel(
                    from_rid="ri.person.zhangwei",
                    link_type="accessedAsset",
                    to_rid="ri.asset.seed_checkpoint_guard",
                )
            )
        else:
            guard.security = {"classification": "secret", "compartments": ["project-x"]}
        db.commit()

    with SessionLocal() as db:
        seed(db)
        checkpoint = db.get(ProjectionCheckpointModel, "graph_links")
        projection = (
            db.execute(
                select(GraphLinkProjectionModel).where(
                    GraphLinkProjectionModel.to_rid == "ri.asset.seed_checkpoint_guard"
                )
            )
            .scalars()
            .one_or_none()
        )

    assert checkpoint is not None
    assert checkpoint.last_outbox_id == 7
    assert checkpoint.lag_seconds == 17.0
    assert projection is None
    _mark_graph_checkpoint_caught_up()
