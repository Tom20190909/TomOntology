import os
import tempfile

os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(tempfile.mkdtemp(), "test.db")

from fastapi.testclient import TestClient  # noqa: E402

from app.db import SessionLocal, init_db  # noqa: E402
from app.main import app  # noqa: E402
from app.seed.access_risk import seed  # noqa: E402

init_db()
with SessionLocal() as _db:
    seed(_db)

client = TestClient(app)
ALICE = {"X-Actor-Id": "alice"}
BOB = {"X-Actor-Id": "bob"}


def test_health():
    assert client.get("/health").json() == {"status": "ok"}


def test_ontology_loaded():
    types = client.get("/ontology/object-types").json()
    keys = {t["key"] for t in types}
    assert {"Person", "Asset", "RiskFinding"} <= keys


def test_objectset_pipeline_and_traversal():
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


def test_action_permission_denied():
    body = {"input": {"person_rid": "ri.person.zhangwei", "asset_rid": "ri.asset.wiki", "reason": "x"}}
    r = client.post("/actions/asset.revoke_access/invoke", json=body, headers=ALICE).json()
    assert r["status"] == "denied"


def test_action_approval_gate_then_apply():
    body = {"input": {"person_rid": "ri.person.zhangwei", "asset_rid": "ri.asset.crm", "reason": "offboarding"}}
    pending = client.post("/actions/asset.revoke_access/invoke", json=body, headers=BOB).json()
    assert pending["status"] == "pending_approval"
    body_ok = dict(body, approve=True)
    applied = client.post("/actions/asset.revoke_access/invoke", json=body_ok, headers=BOB).json()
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
