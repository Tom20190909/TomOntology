from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402

from app.db import SessionLocal, engine, init_db  # noqa: E402
from app.main import app  # noqa: E402
from app.projections.worker import run_projection_once  # noqa: E402
from app.seed.access_risk import seed  # noqa: E402

init_db()
with SessionLocal() as _db:
    seed(_db)

client = TestClient(app)
ALICE = {"X-Actor-Id": "alice"}
BOB = {"X-Actor-Id": "bob"}
DAVE = {"X-Actor-Id": "dave"}


def test_health():
    assert client.get("/health").json() == {"status": "ok"}


def test_ontology_loaded():
    types = client.get("/ontology/object-types").json()
    keys = {t["key"] for t in types}
    assert {"Person", "Asset", "RiskFinding"} <= keys


def test_objectset_pipeline_and_traversal():
    with SessionLocal() as db:
        run_projection_once(db)
        db.commit()
    body = {
        "base_type": "Person",
        "pipeline": [
            {"op": "filter", "args": {"property": "status", "operator": "eq", "value": "active"}},
            {"op": "searchAround", "args": {"linkType": "accessedAsset"}},
        ],
    }
    r = client.post("/objectsets/query", json=body, headers=BOB).json()
    asset_names = {o["properties"]["name"] for o in r["objects"]}
    assert "CRM Prod" in asset_names


def test_property_redaction_high_water():
    r_alice = client.get("/objects/ri.person.zhangwei", headers=ALICE).json()
    r_bob = client.get("/objects/ri.person.zhangwei", headers=BOB).json()
    assert "name" in r_alice["properties"]
    assert "riskScore" not in r_alice["properties"]
    assert "salaryBand" not in r_alice["properties"]
    assert "riskScore" in r_bob["properties"]


def test_objectset_policy_predicate_filters_unauthorized_objects():
    body = {"base_type": "Asset", "pipeline": []}

    alice = client.post("/objectsets/query", json=body, headers=ALICE).json()
    bob = client.post("/objectsets/query", json=body, headers=BOB).json()
    dave = client.post("/objectsets/query", json=body, headers=DAVE).json()

    alice_names = {o["properties"]["name"] for o in alice["objects"]}
    bob_names = {o["properties"]["name"] for o in bob["objects"]}
    dave_names = {o["properties"]["name"] for o in dave["objects"]}

    assert "Internal Wiki" in alice_names
    assert "CRM Prod" not in alice_names
    assert "Secret Vault" not in alice_names
    assert {"CRM Prod", "Secret Vault"} <= bob_names
    assert "CRM Prod" in dave_names
    assert "Secret Vault" not in dave_names


def test_objectset_pagination_uses_pushed_down_visibility(monkeypatch):
    def fail_if_post_filter_is_used(*_args, **_kwargs):
        raise AssertionError("ObjectSet pagination must not rely on post-fetch policy filtering")

    monkeypatch.setattr("app.core.policy.can_see_object", fail_if_post_filter_is_used)

    body = {"base_type": "Asset", "pipeline": [], "limit": 1}
    result = client.post("/objectsets/query", json=body, headers=ALICE).json()

    assert result["total"] == 1
    assert {obj["rid"] for obj in result["objects"]} == {"ri.asset.wiki"}


def test_objectset_does_not_fetch_full_property_json_for_redaction():
    statements: list[str] = []

    def capture_sql(_conn, _cursor, statement, _parameters, _context, _executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", capture_sql)
    try:
        result = client.post("/objectsets/query", json={"base_type": "Person", "pipeline": []}, headers=ALICE)
    finally:
        event.remove(engine, "before_cursor_execute", capture_sql)

    assert result.status_code == 200
    assert not [
        statement
        for statement in statements
        if "SELECT obj.rid, obj.type, obj.primary_key, obj.properties," in statement
    ]


def test_object_links_do_not_leak_hidden_targets():
    alice = client.get("/objects/ri.person.zhangwei", headers=ALICE).json()
    bob = client.get("/objects/ri.person.zhangwei", headers=BOB).json()

    assert "ri.asset.crm" not in alice["links"].get("accessedAsset", [])
    assert "ri.asset.vault" not in alice["links"].get("accessedAsset", [])
    assert {"ri.asset.crm", "ri.asset.vault"} <= set(bob["links"]["accessedAsset"])


def test_objectset_filters_do_not_use_hidden_properties():
    body = {
        "base_type": "Person",
        "pipeline": [{"op": "filter", "args": {"property": "salaryBand", "operator": "eq", "value": "B4"}}],
    }

    alice = client.post("/objectsets/query", json=body, headers=ALICE).json()
    bob = client.post("/objectsets/query", json=body, headers=BOB).json()

    assert alice["objects"] == []
    assert {o["rid"] for o in bob["objects"]} == {"ri.person.zhangwei"}


def test_objectset_search_does_not_use_hidden_properties():
    body = {"base_type": "Person", "pipeline": [{"op": "search", "args": {"query": "B4"}}]}

    alice = client.post("/objectsets/query", json=body, headers=ALICE).json()
    bob = client.post("/objectsets/query", json=body, headers=BOB).json()

    assert alice["objects"] == []
    assert {o["rid"] for o in bob["objects"]} == {"ri.person.zhangwei"}


def test_action_permission_denied():
    body = {"input": {"person_rid": "ri.person.zhangwei", "asset_rid": "ri.asset.wiki", "reason": "x"}}
    r = client.post("/actions/asset.revoke_access/invoke", json=body, headers=ALICE).json()
    assert r["status"] == "denied"


def test_action_approval_gate_then_apply():
    body = {"input": {"person_rid": "ri.person.zhangwei", "asset_rid": "ri.asset.crm", "reason": "offboarding"}}
    pending = client.post("/actions/asset.revoke_access/invoke", json=body, headers=BOB).json()
    assert pending["status"] == "pending_approval"
    applied = client.post(f"/approvals/{pending['approval_id']}/approve", headers=BOB).json()
    assert applied["status"] == "applied"
    assert any(e["op"] == "unlink" for e in applied["edits"])
    edits = client.get("/edits", headers=BOB).json()
    audit = client.get("/audit", headers=BOB).json()
    assert any(e["op"] == "unlink" for e in edits)
    assert any(a["action"] == "asset.revoke_access" and a["status"] == "applied" for a in audit)


def test_action_low_risk_no_approval():
    body = {"input": {"finding_rid": "ri.riskfinding.rf1"}}
    r = client.post("/actions/risk.mark_false_positive/invoke", json=body, headers=BOB).json()
    assert r["status"] == "applied"
