from __future__ import annotations

import json

from app.core import edit_engine
from app.core import edits as E
from app.db import SessionLocal
from app.models import AuditLogModel, ObjectModel, OntologyVectorProjectionModel
from app.projections.worker import run_projection_once
from tests.test_smoke import ALICE, BOB, client


def _project_objects(*rids: str) -> None:
    with SessionLocal() as db:
        edits = [E.modify(rid, "status", "active") for rid in rids if rid.startswith("ri.person.")]
        edits.extend(E.modify(rid, "owner", "it") for rid in rids if rid == "ri.asset.wiki")
        edits.extend(E.modify(rid, "owner", "sales") for rid in rids if rid == "ri.asset.crm")
        assert edit_engine.apply(
            db,
            edits,
            actor="bob",
            action_key="test.ontology_rag_projection",
            idempotency_key=None,
        )
        run_projection_once(db)
        db.commit()


def _project_hidden_salary_person() -> str:
    rid = "ri.person.rag-salary"
    with SessionLocal() as db:
        if db.get(ObjectModel, rid) is None:
            edits = [
                E.create(
                    "Person",
                    primary_key={"employee_id": "E-RAG-1"},
                    properties={
                        "name": "RAG Salary Subject",
                        "email": "rag.salary@example.test",
                        "status": "rag-active",
                        "department": "rag-it",
                        "salaryBand": "RAGCONF",
                    },
                    security={"classification": "internal"},
                    rid=rid,
                )
            ]
        else:
            edits = [
                E.modify(rid, "status", "rag-active"),
                E.modify(rid, "department", "rag-it"),
                E.modify(rid, "salaryBand", "RAGCONF"),
            ]
        assert edit_engine.apply(
            db,
            edits,
            actor="bob",
            action_key="test.ontology_rag_hidden_salary",
            idempotency_key=None,
        )
        run_projection_once(db)
        db.commit()
    return rid


def test_ontology_rag_does_not_recall_unauthorized_objects() -> None:
    _project_objects("ri.asset.crm", "ri.asset.wiki")

    alice = client.post(
        "/ai/rag/search",
        json={"query": "CRM Prod", "base_type": "Asset", "limit": 5},
        headers=ALICE,
    )
    bob = client.post(
        "/ai/rag/search",
        json={"query": "CRM Prod", "base_type": "Asset", "limit": 5},
        headers=BOB,
    )

    assert alice.status_code == 200
    assert bob.status_code == 200
    assert alice.json()["contexts"] == []

    bob_contexts = bob.json()["contexts"]
    assert [context["rid"] for context in bob_contexts] == ["ri.asset.crm"]
    crm_context = bob_contexts[0]
    assert crm_context["schema"]["object_type"] == "Asset"
    assert crm_context["schema"]["properties"]["name"]["classification"] == "internal"
    assert crm_context["source"]["projected_outbox_id"] > 0
    assert crm_context["security"]["classification"] == "confidential"
    assert crm_context["object"]["properties"]["name"] == "CRM Prod"


def test_direct_ontology_rag_search_writes_agent_audit() -> None:
    _project_objects("ri.asset.crm", "ri.asset.wiki")

    response = client.post(
        "/ai/rag/search",
        json={"query": "CRM Prod", "base_type": "Asset", "limit": 5},
        headers=BOB,
    )

    assert response.status_code == 200
    with SessionLocal() as db:
        audit = (
            db.query(AuditLogModel)
            .filter(AuditLogModel.action_key == "ai.rag.search")
            .order_by(AuditLogModel.id.desc())
            .first()
        )

    assert audit is not None
    assert audit.is_agent is True
    assert audit.actor == "agent:bob"
    assert audit.status == "simulated"
    assert audit.decision["base_type"] == "Asset"
    assert audit.decision["context_rids"] == ["ri.asset.crm"]
    assert "query_hash" in audit.decision
    assert "query" not in audit.decision


def test_ontology_rag_scores_only_readable_properties_and_refines_with_objectset() -> None:
    hidden_salary_rid = _project_hidden_salary_person()
    with SessionLocal() as db:
        projection = db.get(OntologyVectorProjectionModel, hidden_salary_rid)
        assert projection is not None
        assert "RAGCONF" not in projection.text
        assert "RAGCONF" not in json.dumps(projection.content)

    alice_hidden_salary = client.post(
        "/ai/rag/search",
        json={"query": "RAGCONF", "base_type": "Person", "limit": 5},
        headers=ALICE,
    )
    bob_hidden_salary = client.post(
        "/ai/rag/search",
        json={"query": "RAGCONF", "base_type": "Person", "limit": 5},
        headers=BOB,
    )
    bob_it_people = client.post(
        "/ai/rag/search",
        json={
            "query": "rag-active",
            "base_type": "Person",
            "pipeline": [{"op": "filter", "args": {"property": "department", "operator": "eq", "value": "rag-it"}}],
            "limit": 5,
        },
        headers=BOB,
    )

    assert alice_hidden_salary.status_code == 200
    assert bob_hidden_salary.status_code == 200
    assert bob_it_people.status_code == 200
    assert alice_hidden_salary.json()["contexts"] == []
    assert [context["rid"] for context in bob_hidden_salary.json()["contexts"]] == [hidden_salary_rid]
    assert [context["rid"] for context in bob_it_people.json()["contexts"]] == [hidden_salary_rid]
