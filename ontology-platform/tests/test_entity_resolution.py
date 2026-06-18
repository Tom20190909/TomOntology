from __future__ import annotations

import uuid

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db import SessionLocal, init_db
from app.entity_resolution.scoring import build_identity_candidate
from app.main import app
from app.models import (
    AuditLogModel,
    EditLogModel,
    EntityResolutionCandidateModel,
    LinkModel,
    ObjectModel,
    OutboxModel,
    TenantModel,
)
from app.seed.access_risk import seed

init_db()
with SessionLocal() as _db:
    seed(_db)

client = TestClient(app)
ALICE = {"X-Actor-Id": "alice"}
BOB = {"X-Actor-Id": "bob"}
CAROL = {"X-Actor-Id": "carol"}


def _unique_key(prefix: str) -> str:
    return f"{prefix}.{uuid.uuid4().hex[:8]}"


def _person_mapping(source_key: str, mapping_id: str) -> dict:
    return {
        "id": mapping_id,
        "source": source_key,
        "target_type": "Person",
        "primary_key": {"employee_id": "$.employee_id"},
        "properties": {
            "email": {"from": "$.email", "write_mode": "pipeline-backed", "classification": "internal"},
            "department": {"from": "$.department", "write_mode": "pipeline-backed", "classification": "internal"},
            "status": {"from": "$.status", "write_mode": "pipeline-backed", "classification": "internal"},
        },
    }


def test_weak_email_match_creates_review_candidate_without_merging() -> None:
    source_key = _unique_key("hr.er.weak")
    batch_key = _unique_key("hr.er.weak.1")
    rule_version = _unique_key("quality.er.weak")
    mapping_id = _unique_key("hr_people_er_weak_v1")
    created = client.post(
        "/sources",
        json={"key": source_key, "kind": "csv", "display_name": source_key, "config": {"path": "people.csv"}},
        headers=BOB,
    )
    assert created.status_code in {201, 409}
    landed = client.post(
        f"/sources/{source_key}/raw-batches",
        json={
            "batch_key": batch_key,
            "rows": [
                {
                    "employee_id": "E-WEAK-1",
                    "email": "zhang.wei@example.com",
                    "department": "sales",
                    "status": "active",
                }
            ],
        },
        headers=BOB,
    )
    assert landed.status_code in {201, 409}
    quality = client.post(
        "/actions/mapping.evaluate_quality/invoke",
        json={
            "input": {
                "batch_key": batch_key,
                "rule_version": rule_version,
                "rules": [
                    {"field": "email", "rule": "matches", "pattern": "^.+@.+$", "on_fail": "quarantine"},
                    {"field": "employee_id", "rule": "not_null", "on_fail": "reject"},
                ],
            }
        },
        headers=BOB,
    )
    assert quality.json()["status"] == "applied"

    response = client.post(
        "/actions/mapping.materialize/invoke",
        json={
            "input": {
                "batch_key": batch_key,
                "rule_version": rule_version,
                "mapping": _person_mapping(source_key, mapping_id),
            }
        },
        headers=BOB,
    )
    repeated = client.post(
        "/actions/mapping.materialize/invoke",
        json={
            "input": {
                "batch_key": batch_key,
                "rule_version": rule_version,
                "mapping": _person_mapping(source_key, mapping_id),
            }
        },
        headers=BOB,
    )

    assert response.json()["status"] == "applied"
    assert [edit["op"] for edit in response.json()["edits"]] == [
        "record_mapping_spec",
        "create",
        "record_er_candidates",
    ]
    candidate_edit = response.json()["edits"][2]
    assert candidate_edit["candidate_count"] == 1
    assert "er_candidates" not in candidate_edit
    assert repeated.json()["status"] == "applied"
    assert repeated.json()["edits"] == []
    with SessionLocal() as db:
        created_obj = (
            db.execute(select(ObjectModel).where(ObjectModel.provenance["mapping_id"].as_string() == mapping_id))
            .scalars()
            .one()
        )
        existing = db.get(ObjectModel, "ri.person.zhangwei")
        candidate = (
            db.execute(
                select(EntityResolutionCandidateModel).where(
                    EntityResolutionCandidateModel.left_rid == "ri.person.zhangwei",
                    EntityResolutionCandidateModel.right_rid == created_obj.rid,
                )
            )
            .scalars()
            .one()
        )
        edit = (
            db.execute(
                select(EditLogModel)
                .where(EditLogModel.op == "record_er_candidates")
                .order_by(EditLogModel.id.desc())
                .limit(1)
            )
            .scalars()
            .one()
        )
        audit = (
            db.execute(
                select(AuditLogModel)
                .where(AuditLogModel.action_key == "mapping.materialize", AuditLogModel.edits != [])
                .order_by(AuditLogModel.id.desc())
                .limit(1)
            )
            .scalars()
            .one()
        )
        outbox = db.execute(select(OutboxModel).order_by(OutboxModel.id.desc()).limit(1)).scalars().one()
    listed = client.get("/entity-resolution/candidates?object_type=Person", headers=BOB)
    hidden = client.get("/entity-resolution/candidates?object_type=Person", headers=CAROL)
    assert existing is not None
    assert existing.deleted is False
    assert created_obj.deleted is False
    assert candidate.object_type == "Person"
    assert candidate.match_kind == "weak"
    assert candidate.relation == "possibly_same_as"
    assert candidate.score_band == "review"
    assert round(candidate.confidence, 2) == 0.85
    assert candidate.features == {"email_exact": 0.65, "department_exact": 0.15, "status_exact": 0.05}
    assert candidate.evidence["probabilistic"]["email"]["strategy"] == "same_normalized_email"
    assert candidate.evidence["probabilistic"]["department"]["matched"] is True
    assert candidate.evidence["probabilistic"]["status"]["matched"] is True
    assert candidate.evidence["graph_context"]["shared_links"] == []
    assert candidate.status == "pending"
    assert candidate.confidence < 1
    assert candidate.reason == {"field": "email", "strategy": "same_normalized_email"}
    assert edit.payload["candidate_count"] == 1
    assert "er_candidates" not in edit.payload
    assert audit.edits[2]["candidate_count"] == 1
    assert "er_candidates" not in audit.edits[2]
    assert outbox.payload["edits"][2]["candidate_count"] == 1
    assert "er_candidates" not in outbox.payload["edits"][2]
    assert listed.status_code == 200
    listed_candidate = next(item for item in listed.json()["candidates"] if item["id"] == candidate.id)
    assert listed_candidate["relation"] == "possibly_same_as"
    assert listed_candidate["score_band"] == "review"
    assert listed_candidate["features"] == candidate.features
    assert hidden.status_code == 200
    assert all(item["object_type"] != "Person" for item in hidden.json()["candidates"])


def test_entity_resolution_candidate_api_redacts_untrusted_evidence_fields() -> None:
    match_version = _unique_key("unsafe-er-evidence")
    with SessionLocal() as db:
        candidate = EntityResolutionCandidateModel(
            object_type="Person",
            left_rid="ri.person.zhangwei",
            right_rid="ri.person.lina",
            match_kind="weak",
            relation="possibly_same_as",
            confidence=0.65,
            reason={"field": "email", "strategy": "same_normalized_email"},
            features={"email_exact": 0.65},
            evidence={
                "probabilistic": {
                    "email": {
                        "matched": True,
                        "weight": 0.65,
                        "strategy": "same_normalized_email",
                        "raw_left_email": "zhang.wei@example.com",
                    }
                },
                "graph_context": {"shared_links": []},
                "raw_source_row": {"email": "zhang.wei@example.com"},
                "conflict": {"status": True, "raw_status": "terminated"},
                "supersession": {"pointer": "mergedInto", "raw_target": "ri.person.zhangwei"},
            },
            score_band="review",
            match_version=match_version,
            created_by="bob",
        )
        db.add(candidate)
        db.commit()
        candidate_id = candidate.id

    listed = client.get("/entity-resolution/candidates?object_type=Person", headers=BOB)

    assert listed.status_code == 200
    listed_candidate = next(item for item in listed.json()["candidates"] if item["id"] == candidate_id)
    assert listed_candidate["evidence"] == {
        "probabilistic": {"email": {"matched": True, "strategy": "same_normalized_email", "weight": 0.65}},
        "graph_context": {"shared_links": []},
        "conflict": {"status": True},
        "supersession": {"pointer": "mergedInto"},
    }


def test_same_batch_weak_email_matches_create_review_candidate_between_new_objects() -> None:
    source_key = "hr.er.samebatch"
    batch_key = "hr.er.samebatch.1"
    rule_version = "quality.er.samebatch"
    mapping_id = "hr_people_er_samebatch_v1"
    created = client.post(
        "/sources",
        json={"key": source_key, "kind": "csv", "display_name": source_key, "config": {"path": "people.csv"}},
        headers=BOB,
    )
    assert created.status_code in {201, 409}
    landed = client.post(
        f"/sources/{source_key}/raw-batches",
        json={
            "batch_key": batch_key,
            "rows": [
                {
                    "employee_id": "E-WEAK-BATCH-1",
                    "email": "same@example.test",
                    "department": "sales",
                    "status": "active",
                },
                {
                    "employee_id": "E-WEAK-BATCH-2",
                    "email": " SAME@example.test ",
                    "department": "sales",
                    "status": "active",
                },
            ],
        },
        headers=BOB,
    )
    assert landed.status_code in {201, 409}
    quality = client.post(
        "/actions/mapping.evaluate_quality/invoke",
        json={
            "input": {
                "batch_key": batch_key,
                "rule_version": rule_version,
                "rules": [
                    {"field": "email", "rule": "matches", "pattern": "^\\s*.+@.+\\s*$", "on_fail": "quarantine"},
                    {"field": "employee_id", "rule": "not_null", "on_fail": "reject"},
                ],
            }
        },
        headers=BOB,
    )
    assert quality.json()["status"] == "applied"

    response = client.post(
        "/actions/mapping.materialize/invoke",
        json={
            "input": {
                "batch_key": batch_key,
                "rule_version": rule_version,
                "mapping": _person_mapping(source_key, mapping_id),
            }
        },
        headers=BOB,
    )

    assert response.json()["status"] == "applied"
    assert [edit["op"] for edit in response.json()["edits"]] == [
        "record_mapping_spec",
        "create",
        "create",
        "record_er_candidates",
    ]
    assert response.json()["edits"][3]["candidate_count"] == 1
    with SessionLocal() as db:
        created_objects = (
            db.execute(select(ObjectModel).where(ObjectModel.provenance["mapping_id"].as_string() == mapping_id))
            .scalars()
            .all()
        )
        candidates = (
            db.execute(
                select(EntityResolutionCandidateModel).where(
                    EntityResolutionCandidateModel.left_rid.in_([obj.rid for obj in created_objects]),
                    EntityResolutionCandidateModel.right_rid.in_([obj.rid for obj in created_objects]),
                )
            )
            .scalars()
            .all()
        )
    assert len(created_objects) == 2
    assert len(candidates) == 1


def test_graph_context_evidence_boosts_identity_candidate_score() -> None:
    left_rid = f"ri.person.graph_left.{uuid.uuid4().hex[:8]}"
    right_rid = f"ri.person.graph_right.{uuid.uuid4().hex[:8]}"
    properties = {"email": "graph.match@example.test", "department": "sales", "status": "active"}
    with SessionLocal() as db:
        db.add(
            ObjectModel(
                rid=left_rid,
                type="Person",
                primary_key={"employee_id": left_rid},
                properties=properties,
                security={"classification": "internal"},
            )
        )
        db.add(
            ObjectModel(
                rid=right_rid,
                type="Person",
                primary_key={"employee_id": right_rid},
                properties=properties,
                security={"classification": "internal"},
            )
        )
        db.add(LinkModel(from_rid=left_rid, link_type="accessedAsset", to_rid="ri.asset.wiki"))
        db.add(LinkModel(from_rid=right_rid, link_type="accessedAsset", to_rid="ri.asset.wiki"))
        db.commit()

        candidate = build_identity_candidate(db, "Person", left_rid, right_rid, properties, properties)

    assert round(candidate["confidence"], 2) == 0.95
    assert candidate["relation"] == "same_as"
    assert candidate["features"]["shared_link_count"] == 0.1
    assert candidate["score_band"] == "auto"
    assert candidate["evidence"]["graph_context"]["shared_links"] == [
        {"link_type": "accessedAsset", "to_rid": "ri.asset.wiki"}
    ]


def test_graph_context_ignores_cross_tenant_and_deleted_shared_targets() -> None:
    left_rid = f"ri.person.graph_leak_left.{uuid.uuid4().hex[:8]}"
    right_rid = f"ri.person.graph_leak_right.{uuid.uuid4().hex[:8]}"
    foreign_tenant = f"er-foreign-{uuid.uuid4().hex[:8]}"
    foreign_target = f"ri.asset.foreign.{uuid.uuid4().hex[:8]}"
    deleted_target = f"ri.asset.deleted.{uuid.uuid4().hex[:8]}"
    properties = {"email": "graph.leak@example.test", "department": "sales", "status": "active"}
    with SessionLocal() as db:
        db.add(TenantModel(key=foreign_tenant, display_name=foreign_tenant))
        db.add_all(
            [
                ObjectModel(
                    rid=left_rid,
                    type="Person",
                    primary_key={"employee_id": left_rid},
                    properties=properties,
                    security={"classification": "internal"},
                ),
                ObjectModel(
                    rid=right_rid,
                    type="Person",
                    primary_key={"employee_id": right_rid},
                    properties=properties,
                    security={"classification": "internal"},
                ),
                ObjectModel(
                    rid=foreign_target,
                    tenant_key=foreign_tenant,
                    type="Asset",
                    primary_key={"asset_id": foreign_target},
                    properties={"name": "foreign"},
                    security={"classification": "internal"},
                ),
                ObjectModel(
                    rid=deleted_target,
                    type="Asset",
                    primary_key={"asset_id": deleted_target},
                    properties={"name": "deleted"},
                    security={"classification": "internal"},
                    deleted=True,
                ),
                LinkModel(from_rid=left_rid, link_type="accessedAsset", to_rid=foreign_target),
                LinkModel(from_rid=right_rid, link_type="accessedAsset", to_rid=foreign_target),
                LinkModel(from_rid=left_rid, link_type="accessedAsset", to_rid=deleted_target),
                LinkModel(from_rid=right_rid, link_type="accessedAsset", to_rid=deleted_target),
            ]
        )
        db.commit()

        candidate = build_identity_candidate(db, "Person", left_rid, right_rid, properties, properties)

    assert round(candidate["confidence"], 2) == 0.85
    assert candidate["relation"] == "possibly_same_as"
    assert "shared_link_count" not in candidate["features"]
    assert candidate["evidence"]["graph_context"]["shared_links"] == []


def test_entity_resolution_scorer_outputs_conflict_and_supersedes_relations() -> None:
    with SessionLocal() as db:
        conflict = build_identity_candidate(
            db,
            "Person",
            "ri.person.zhangwei",
            "ri.person.lina",
            {"email": "conflict@example.test", "department": "sales", "status": "active"},
            {"email": "conflict@example.test", "department": "sales", "status": "terminated"},
        )
        supersedes = build_identity_candidate(
            db,
            "Person",
            "ri.person.zhangwei",
            "ri.person.lina",
            {"email": "merge@example.test", "department": "sales", "status": "active"},
            {
                "email": "merge@example.test",
                "department": "sales",
                "status": "inactive",
                "mergedInto": "ri.person.zhangwei",
            },
        )
        supersedes_with_terminal_conflict = build_identity_candidate(
            db,
            "Person",
            "ri.person.zhangwei",
            "ri.person.lina",
            {"email": "merge-conflict@example.test", "department": "sales", "status": "active"},
            {
                "email": "merge-conflict@example.test",
                "department": "sales",
                "status": "terminated",
                "mergedInto": "ri.person.zhangwei",
            },
        )

    assert conflict["relation"] == "conflicts_with"
    assert conflict["score_band"] == "reject"
    assert supersedes["relation"] == "supersedes"
    assert supersedes["score_band"] == "auto"
    assert supersedes_with_terminal_conflict["relation"] == "conflicts_with"
    assert supersedes_with_terminal_conflict["score_band"] == "reject"


def test_merge_identity_action_supersedes_candidate_object_with_auditable_edits() -> None:
    source_key = "hr.er.merge"
    batch_key = "hr.er.merge.1"
    rule_version = "quality.er.merge"
    mapping_id = "hr_people_er_merge_v1"
    created = client.post(
        "/sources",
        json={"key": source_key, "kind": "csv", "display_name": source_key, "config": {"path": "people.csv"}},
        headers=BOB,
    )
    assert created.status_code in {201, 409}
    landed = client.post(
        f"/sources/{source_key}/raw-batches",
        json={
            "batch_key": batch_key,
            "rows": [
                {
                    "employee_id": "E-MERGE-1",
                    "email": "zhang.wei@example.com",
                    "department": "sales",
                    "status": "active",
                }
            ],
        },
        headers=BOB,
    )
    assert landed.status_code in {201, 409}
    quality = client.post(
        "/actions/mapping.evaluate_quality/invoke",
        json={
            "input": {
                "batch_key": batch_key,
                "rule_version": rule_version,
                "rules": [
                    {"field": "email", "rule": "matches", "pattern": "^.+@.+$", "on_fail": "quarantine"},
                    {"field": "employee_id", "rule": "not_null", "on_fail": "reject"},
                ],
            }
        },
        headers=BOB,
    )
    assert quality.json()["status"] == "applied"
    materialized = client.post(
        "/actions/mapping.materialize/invoke",
        json={
            "input": {
                "batch_key": batch_key,
                "rule_version": rule_version,
                "mapping": _person_mapping(source_key, mapping_id),
            }
        },
        headers=BOB,
    )
    assert materialized.json()["status"] == "applied"
    with SessionLocal() as db:
        created_obj = (
            db.execute(select(ObjectModel).where(ObjectModel.provenance["mapping_id"].as_string() == mapping_id))
            .scalars()
            .one()
        )
        candidate = (
            db.execute(
                select(EntityResolutionCandidateModel).where(
                    EntityResolutionCandidateModel.left_rid == "ri.person.zhangwei",
                    EntityResolutionCandidateModel.right_rid == created_obj.rid,
                )
            )
            .scalars()
            .one()
        )

    payload = {
        "input": {
            "candidate_id": candidate.id,
            "survivor_rid": "ri.person.zhangwei",
            "superseded_rid": created_obj.rid,
            "reason": "reviewed weak email match",
        }
    }
    denied = client.post("/actions/identity.merge_identity/invoke", json=payload, headers=ALICE)
    first = client.post("/actions/identity.merge_identity/invoke", json=payload, headers=BOB)
    second = client.post("/actions/identity.merge_identity/invoke", json=payload, headers=BOB)

    assert denied.json()["status"] == "denied"
    assert first.json()["status"] == "applied"
    assert [edit["op"] for edit in first.json()["edits"]] == ["modify", "modify", "resolve_er_candidate", "delete"]
    assert second.json()["status"] == "applied"
    assert second.json()["edits"] == []
    with SessionLocal() as db:
        survivor = db.get(ObjectModel, "ri.person.zhangwei")
        superseded = db.get(ObjectModel, created_obj.rid)
        resolved_candidate = db.get(EntityResolutionCandidateModel, candidate.id)
        merge_edits = (
            db.execute(
                select(EditLogModel)
                .where(EditLogModel.action_key == "identity.merge_identity")
                .order_by(EditLogModel.id)
            )
            .scalars()
            .all()
        )
        outbox = db.execute(select(OutboxModel).order_by(OutboxModel.id.desc()).limit(1)).scalars().one()
    assert survivor is not None
    assert survivor.deleted is False
    assert superseded is not None
    assert superseded.deleted is True
    assert superseded.properties["mergedInto"] == "ri.person.zhangwei"
    assert superseded.properties["mergeReason"] == "reviewed weak email match"
    assert resolved_candidate is not None
    assert resolved_candidate.status == "accepted"
    assert [edit.op for edit in merge_edits] == ["modify", "modify", "resolve_er_candidate", "delete"]
    assert outbox.payload["action_key"] == "identity.merge_identity"
    assert [edit["op"] for edit in outbox.payload["edits"]] == [
        "modify",
        "modify",
        "resolve_er_candidate",
        "delete",
    ]
    resolved_payload = outbox.payload["edits"][2]
    assert resolved_payload["candidate_id"] == candidate.id
    assert resolved_payload["candidate"]["match_kind"] == "weak"
    assert resolved_payload["candidate"]["confidence"] == candidate.confidence
    assert resolved_payload["candidate"]["left_rid"] == "ri.person.zhangwei"
    assert resolved_payload["candidate"]["right_rid"] == created_obj.rid
