import uuid

from sqlalchemy import event, select

from app.core import edit_engine
from app.core.edits import modify
from app.db import SessionLocal, engine
from app.models import GraphLinkProjectionModel, LinkModel, OutboxModel, ProjectionCheckpointModel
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
            db.add(
                LinkModel(
                    link_type="accessedAsset",
                    from_rid="ri.person.zhangwei",
                    to_rid="ri.asset.crm",
                )
            )
        outbox = OutboxModel(topic="test.workbench.graph_projection", payload={"test": "zhangwei-crm"})
        db.add(outbox)
        db.flush()
        projection = (
            db.execute(
                select(GraphLinkProjectionModel).where(
                    GraphLinkProjectionModel.from_rid == "ri.person.zhangwei",
                    GraphLinkProjectionModel.link_type == "accessedAsset",
                    GraphLinkProjectionModel.to_rid == "ri.asset.crm",
                )
            )
            .scalars()
            .one_or_none()
        )
        if projection is None:
            db.add(
                GraphLinkProjectionModel(
                    tenant_key="default",
                    from_rid="ri.person.zhangwei",
                    link_type="accessedAsset",
                    to_rid="ri.asset.crm",
                    deleted=False,
                    projected_outbox_id=outbox.id,
                )
            )
        else:
            projection.deleted = False
            projection.projected_outbox_id = outbox.id
        checkpoint = db.get(ProjectionCheckpointModel, "graph_links")
        if checkpoint is None:
            db.add(ProjectionCheckpointModel(name="graph_links", last_outbox_id=outbox.id, lag_seconds=0.0))
        else:
            checkpoint.lag_seconds = 0.0
            checkpoint.last_outbox_id = max(checkpoint.last_outbox_id, outbox.id)
        db.commit()


def test_workbench_object_list_uses_objectset_policy() -> None:
    alice = client.get("/workbench/objects", params={"object_type": "Asset"}, headers=ALICE)
    bob = client.get(
        "/workbench/objects",
        params={"object_type": "Asset", "search": "crm"},
        headers=BOB,
    )

    assert alice.status_code == 200
    assert bob.status_code == 200
    alice_names = {obj["properties"]["name"] for obj in alice.json()["objects"]}
    bob_names = {obj["properties"]["name"] for obj in bob.json()["objects"]}
    assert alice_names == {"Internal Wiki"}
    assert "CRM Prod" not in alice_names
    assert "Secret Vault" not in alice_names
    assert bob_names == {"CRM Prod"}
    assert {"Person", "Asset", "RiskFinding"} <= {item["key"] for item in alice.json()["available_types"]}


def test_workbench_object_graph_returns_visible_cytoscape_elements() -> None:
    _ensure_zhangwei_crm_link()

    alice = client.get("/workbench/objects/ri.person.zhangwei/graph", headers=ALICE)
    bob = client.get("/workbench/objects/ri.asset.crm/graph", headers=BOB)

    assert alice.status_code == 200
    assert bob.status_code == 200
    alice_node_ids = {node["data"]["id"] for node in alice.json()["nodes"]}
    alice_edge_targets = {edge["data"]["target"] for edge in alice.json()["edges"]}
    assert "ri.person.zhangwei" in alice_node_ids
    assert "ri.asset.crm" not in alice_node_ids
    assert "ri.asset.vault" not in alice_node_ids
    assert "ri.asset.crm" not in alice_edge_targets

    bob_body = bob.json()
    bob_node_ids = {node["data"]["id"] for node in bob_body["nodes"]}
    assert {"ri.asset.crm", "ri.person.zhangwei"} <= bob_node_ids
    assert any(
        edge["data"]["source"] == "ri.person.zhangwei"
        and edge["data"]["target"] == "ri.asset.crm"
        and edge["data"]["link_type"] == "accessedAsset"
        for edge in bob_body["edges"]
    )


def test_workbench_relationship_views_do_not_fetch_hidden_neighbor_objects() -> None:
    _ensure_zhangwei_crm_link()
    statements: list[tuple[str, object]] = []

    def capture_sql(_conn, _cursor, statement, parameters, _context, _executemany):
        statements.append((statement, parameters))

    event.listen(engine, "before_cursor_execute", capture_sql)
    try:
        assert client.get("/workbench/objects/ri.person.zhangwei", headers=ALICE).status_code == 200
        assert client.get("/workbench/objects/ri.person.zhangwei/graph", headers=ALICE).status_code == 200
    finally:
        event.remove(engine, "before_cursor_execute", capture_sql)

    unguarded_hidden_object_fetches = [
        (statement, parameters)
        for statement, parameters in statements
        if "FROM obj" in statement
        and {"ri.asset.crm", "ri.asset.vault"} & set(str(parameters).split("'"))
        and "json_extract(obj.security" not in statement
    ]
    assert unguarded_hidden_object_fetches == []


def test_workbench_root_object_does_not_probe_hidden_rids() -> None:
    statements: list[tuple[str, object]] = []

    def capture_sql(_conn, _cursor, statement, parameters, _context, _executemany):
        statements.append((statement, parameters))

    event.listen(engine, "before_cursor_execute", capture_sql)
    try:
        hidden_page = client.get("/workbench/objects/ri.asset.crm", headers=ALICE)
        missing_page = client.get("/workbench/objects/ri.asset.missing", headers=ALICE)
        hidden_graph = client.get("/workbench/objects/ri.asset.crm/graph", headers=ALICE)
        missing_graph = client.get("/workbench/objects/ri.asset.missing/graph", headers=ALICE)
    finally:
        event.remove(engine, "before_cursor_execute", capture_sql)

    assert hidden_page.status_code == 404
    assert missing_page.status_code == 404
    assert hidden_graph.status_code == 404
    assert missing_graph.status_code == 404
    unguarded_hidden_root_fetches = [
        (statement, parameters)
        for statement, parameters in statements
        if "FROM obj" in statement
        and "ri.asset.crm" in str(parameters)
        and "json_extract(obj.security" not in statement
    ]
    assert unguarded_hidden_root_fetches == []


def test_workbench_recent_activity_redacts_hidden_property_payloads() -> None:
    action_key = f"test.workbench.hidden_history.{uuid.uuid4().hex}"
    hidden_value = f"WB-HIDDEN-{uuid.uuid4().hex}"
    with SessionLocal() as db:
        edit_engine.apply(
            db,
            [modify("ri.person.zhangwei", "salaryBand", hidden_value)],
            actor="test",
            action_key=action_key,
            idempotency_key=action_key,
        )
        db.commit()

    body = client.get("/workbench/objects/ri.person.zhangwei", headers=ALICE).json()
    matching_events = [event for event in body["recent_activity"] if event["action"] == action_key]

    assert matching_events
    assert "salaryBand" not in str(matching_events)
    assert hidden_value not in str(matching_events)
    assert "[redacted-property]" in str(matching_events)


def test_workbench_object_page_returns_policy_safe_context() -> None:
    _ensure_zhangwei_crm_link()
    with SessionLocal() as db:
        edit_engine.apply(
            db,
            [modify("ri.asset.crm", "owner", "platform-security")],
            actor="test",
            action_key="test.workbench.history",
            idempotency_key="test-workbench-object-page-history",
        )
        db.commit()

    alice_response = client.get("/workbench/objects/ri.person.zhangwei", headers=ALICE)
    response = client.get("/workbench/objects/ri.asset.crm", headers=BOB)

    assert alice_response.status_code == 200
    alice_body = alice_response.json()
    assert "salaryBand" not in alice_body["object"]["properties"]
    assert "riskScore" not in alice_body["object"]["properties"]
    assert alice_body["relationships"]["outgoing"].get("accessedAsset", []) == []
    assert any(action["key"] == "access.request_review" for action in alice_body["actions"])
    assert response.status_code == 200
    body = response.json()
    assert body["object"]["rid"] == "ri.asset.crm"
    assert body["object"]["properties"]["name"] == "CRM Prod"
    assert any(action["key"] == "asset.revoke_access" for action in body["actions"])
    assert any(related["rid"] == "ri.person.zhangwei" for related in body["relationships"]["incoming"]["accessedAsset"])
    assert any(event["action"] == "test.workbench.history" for event in body["recent_activity"])
