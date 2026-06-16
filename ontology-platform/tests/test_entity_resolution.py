from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db import SessionLocal, init_db
from app.main import app
from app.models import AuditLogModel, EditLogModel, EntityResolutionCandidateModel, ObjectModel, OutboxModel
from app.seed.access_risk import seed

init_db()
with SessionLocal() as _db:
    seed(_db)

client = TestClient(app)
BOB = {"X-Actor-Id": "bob"}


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
    source_key = "hr.er.weak"
    batch_key = "hr.er.weak.1"
    rule_version = "quality.er.weak"
    mapping_id = "hr_people_er_weak_v1"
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
    assert [edit["op"] for edit in response.json()["edits"]] == ["create", "record_er_candidates"]
    candidate_edit = response.json()["edits"][1]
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
    assert existing is not None
    assert existing.deleted is False
    assert created_obj.deleted is False
    assert candidate.object_type == "Person"
    assert candidate.match_kind == "weak"
    assert candidate.status == "pending"
    assert candidate.confidence < 1
    assert candidate.reason == {"field": "email", "strategy": "same_normalized_email"}
    assert edit.payload["candidate_count"] == 1
    assert "er_candidates" not in edit.payload
    assert audit.edits[1]["candidate_count"] == 1
    assert "er_candidates" not in audit.edits[1]
    assert outbox.payload["edits"][1]["candidate_count"] == 1
    assert "er_candidates" not in outbox.payload["edits"][1]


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
    assert [edit["op"] for edit in response.json()["edits"]] == ["create", "create", "record_er_candidates"]
    assert response.json()["edits"][2]["candidate_count"] == 1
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
