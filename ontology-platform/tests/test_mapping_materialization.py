from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db import SessionLocal, init_db
from app.main import app
from app.models import (
    AuditLogModel,
    EditLogModel,
    MappingSpecModel,
    ObjectModel,
    OutboxModel,
    RawBatchModel,
    TenantMembershipModel,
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
BOB_MAT_ACME = {"X-Actor-Id": "bob", "X-Tenant-Id": "mat-acme"}


def _land_people_batch(source_key: str, batch_key: str, employee_prefix: str = "E-MAT") -> None:
    created = client.post(
        "/sources",
        json={
            "key": source_key,
            "kind": "csv",
            "display_name": source_key,
            "config": {"path": "people.csv"},
        },
        headers=BOB,
    )
    assert created.status_code in {201, 409}
    landed = client.post(
        f"/sources/{source_key}/raw-batches",
        json={
            "batch_key": batch_key,
            "rows": [
                {
                    "employee_id": f"{employee_prefix}-1",
                    "email": "clean@example.test",
                    "department": "it",
                    "status": "active",
                },
                {
                    "employee_id": f"{employee_prefix}-2",
                    "email": "not-an-email",
                    "department": "sales",
                    "status": "active",
                },
                {
                    "employee_id": "",
                    "email": "missing-id@example.test",
                    "department": "ops",
                    "status": "active",
                },
            ],
        },
        headers=BOB,
    )
    assert landed.status_code in {201, 409}


def _quality_payload(batch_key: str, rule_version: str) -> dict:
    return {
        "input": {
            "batch_key": batch_key,
            "rule_version": rule_version,
            "rules": [
                {"field": "email", "rule": "matches", "pattern": "^.+@.+$", "on_fail": "quarantine"},
                {"field": "employee_id", "rule": "not_null", "on_fail": "reject"},
            ],
        }
    }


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


def _ensure_mat_acme() -> None:
    with SessionLocal() as db:
        if db.get(TenantModel, "mat-acme") is None:
            db.add(TenantModel(key="mat-acme", display_name="Materialization Acme"))
        if db.get(TenantMembershipModel, {"tenant_key": "mat-acme", "actor_id": "bob"}) is None:
            db.add(
                TenantMembershipModel(
                    tenant_key="mat-acme",
                    actor_id="bob",
                    roles=["security-admin", "admin"],
                )
            )
        db.commit()
    installed = client.post(
        "/platform/tenants/mat-acme/packages/enterprise_access_risk/install",
        headers=BOB_MAT_ACME,
    )
    assert installed.status_code in {201, 409}


def _objects_for_mapping(mapping_id: str) -> list[ObjectModel]:
    with SessionLocal() as db:
        rows = db.execute(select(ObjectModel).where(ObjectModel.type == "Person")).scalars().all()
    return [row for row in rows if row.provenance.get("mapping_id") == mapping_id]


def test_mapping_materializes_only_clean_rows_with_provenance_and_idempotency() -> None:
    source_key = "hr.materialize.people"
    batch_key = "hr.materialize.people.1"
    rule_version = "quality.materialize.v1"
    mapping_id = "hr_people_materialize_v1"
    _land_people_batch(source_key, batch_key)
    quality = client.post(
        "/actions/mapping.evaluate_quality/invoke",
        json=_quality_payload(batch_key, rule_version),
        headers=BOB,
    )
    assert quality.json()["status"] == "applied"

    payload = {
        "input": {
            "batch_key": batch_key,
            "rule_version": rule_version,
            "mapping": _person_mapping(source_key, mapping_id),
        }
    }

    denied = client.post("/actions/mapping.materialize/invoke", json=payload, headers=ALICE)
    first = client.post("/actions/mapping.materialize/invoke", json=payload, headers=BOB)
    second = client.post("/actions/mapping.materialize/invoke", json=payload, headers=BOB)

    assert denied.json()["status"] == "denied"
    assert first.json()["status"] == "applied"
    assert [edit["op"] for edit in first.json()["edits"]] == ["record_mapping_spec", "create"]
    assert second.json()["status"] == "applied"
    assert second.json()["edits"] == []

    objects = _objects_for_mapping(mapping_id)
    assert len(objects) == 1
    obj = objects[0]
    assert obj.primary_key == {"employee_id": "E-MAT-1"}
    assert obj.properties == {"email": "clean@example.test", "department": "it", "status": "active"}
    assert obj.security["classification"] == "internal"
    assert obj.provenance["source_key"] == source_key
    assert obj.provenance["source_version"] == 1
    assert obj.provenance["batch_key"] == batch_key
    assert obj.provenance["row_ordinal"] == 0
    assert obj.provenance["rule_version"] == rule_version
    assert len(obj.provenance["mapping_hash"]) == 64
    assert "raw_data" not in obj.provenance

    with SessionLocal() as db:
        edit = (
            db.execute(
                select(EditLogModel)
                .where(EditLogModel.action_key == "mapping.materialize")
                .order_by(EditLogModel.id.desc())
                .limit(1)
            )
            .scalars()
            .one()
        )
        audits = (
            db.execute(
                select(AuditLogModel)
                .where(AuditLogModel.action_key == "mapping.materialize")
                .order_by(AuditLogModel.id.desc())
            )
            .scalars()
            .all()
        )
        outbox = db.execute(select(OutboxModel).order_by(OutboxModel.id.desc()).limit(1)).scalars().one()

    audit = next(row for row in audits if row.edits)
    audit_create = next(row for row in audit.edits if row["op"] == "create")
    outbox_create = next(row for row in outbox.payload["edits"] if row["op"] == "create")
    assert edit.payload["provenance"]["mapping_id"] == mapping_id
    assert edit.payload["provenance"]["mapping_hash"] == obj.provenance["mapping_hash"]
    assert "raw_data" not in edit.payload["provenance"]
    assert audit_create["provenance"]["batch_key"] == batch_key
    assert "raw_data" not in audit_create["provenance"]
    assert outbox_create["provenance"]["rule_version"] == rule_version
    assert "raw_data" not in outbox_create["provenance"]

    remapped = _person_mapping(source_key, "hr_people_materialize_v2")
    remapped["properties"] = dict(remapped["properties"])
    remapped["properties"]["email"] = dict(remapped["properties"]["email"])
    remapped["properties"]["email"]["classification"] = "internal"
    repeat_with_new_mapping_id = client.post(
        "/actions/mapping.materialize/invoke",
        json={
            "input": {
                "batch_key": batch_key,
                "rule_version": rule_version,
                "mapping": remapped,
            }
        },
        headers=BOB,
    )
    assert repeat_with_new_mapping_id.json()["status"] == "applied"
    assert repeat_with_new_mapping_id.json()["edits"] == []
    assert len(_objects_for_mapping(mapping_id)) == 1


def test_mapping_materialization_identity_lookup_is_tenant_scoped() -> None:
    _ensure_mat_acme()
    source_key = "hr.materialize.tenant"
    batch_key = "hr.materialize.tenant.1"
    rule_version = "quality.materialize.tenant.v1"
    mapping_id = "hr_people_materialize_tenant_v1"
    created = client.post(
        "/sources",
        json={
            "key": source_key,
            "kind": "csv",
            "display_name": source_key,
            "config": {"path": "people.csv"},
        },
        headers=BOB_MAT_ACME,
    )
    assert created.status_code in {201, 409}
    landed = client.post(
        f"/sources/{source_key}/raw-batches",
        json={
            "batch_key": batch_key,
            "rows": [
                {
                    "employee_id": "E10086",
                    "email": "zhang.wei@example.com",
                    "department": "sales",
                    "status": "active",
                }
            ],
        },
        headers=BOB_MAT_ACME,
    )
    assert landed.status_code in {201, 409}
    quality = client.post(
        "/actions/mapping.evaluate_quality/invoke",
        json=_quality_payload(batch_key, rule_version),
        headers=BOB_MAT_ACME,
    )
    materialized = client.post(
        "/actions/mapping.materialize/invoke",
        json={
            "input": {
                "batch_key": batch_key,
                "rule_version": rule_version,
                "mapping": _person_mapping(source_key, mapping_id),
            }
        },
        headers=BOB_MAT_ACME,
    )

    assert quality.json()["status"] == "applied"
    assert materialized.json()["status"] == "applied"
    with SessionLocal() as db:
        rows = (
            db.execute(
                select(ObjectModel).where(
                    ObjectModel.tenant_key == "mat-acme",
                    ObjectModel.type == "Person",
                )
            )
            .scalars()
            .all()
        )
    created_people = [
        row
        for row in rows
        if row.primary_key == {"employee_id": "E10086"} and row.provenance.get("mapping_id") == mapping_id
    ]
    assert len(created_people) == 1


def test_property_provenance_explains_materialized_property_without_raw_data() -> None:
    source_key = "hr.materialize.provenance"
    batch_key = "hr.materialize.provenance.1"
    rule_version = "quality.provenance.v1"
    mapping_id = "hr_people_provenance_v1"
    _land_people_batch(source_key, batch_key, "E-PROV")
    quality = client.post(
        "/actions/mapping.evaluate_quality/invoke",
        json=_quality_payload(batch_key, rule_version),
        headers=BOB,
    )
    assert quality.json()["status"] == "applied"
    mapping = _person_mapping(source_key, mapping_id)
    mapping["confidence"] = 0.97
    mapping["properties"]["email"]["confidence"] = 0.98
    materialized = client.post(
        "/actions/mapping.materialize/invoke",
        json={
            "input": {
                "batch_key": batch_key,
                "rule_version": rule_version,
                "mapping": mapping,
            }
        },
        headers=BOB,
    )
    assert materialized.json()["status"] == "applied"
    obj = _objects_for_mapping(mapping_id)[0]

    response = client.get(f"/objects/{obj.rid}/properties/email/provenance", headers=BOB)

    assert response.status_code == 200
    body = response.json()
    assert body["rid"] == obj.rid
    assert body["property"] == "email"
    assert body["mapping"] == {"id": mapping_id, "hash": obj.provenance["mapping_hash"]}
    assert body["property_mapping"] == {
        "from": "$.email",
        "write_mode": "pipeline-backed",
        "classification": "internal",
        "confidence": 0.98,
    }
    assert body["source"] == {"key": source_key, "version": 1}
    assert body["raw_batch"]["key"] == batch_key
    assert body["raw_row"]["id"] == obj.provenance["row_id"]
    assert body["raw_row"]["ordinal"] == 0
    assert body["quality_decision"]["id"] == obj.provenance["quality_decision_id"]
    assert body["quality_decision"]["status"] == "clean"
    assert body["quality_decision"]["rule_version"] == rule_version
    assert body["materialized_at"] is not None
    assert "raw_data" not in str(body)
    assert "clean@example.test" not in str(body)

    with SessionLocal() as db:
        mapping_spec = db.get(MappingSpecModel, obj.provenance["mapping_hash"])

    assert mapping_spec is not None
    assert mapping_spec.mapping_id == mapping_id
    assert mapping_spec.spec["confidence"] == 0.97
    assert mapping_spec.spec["properties"]["email"]["from"] == "$.email"

    forbidden = client.get(f"/objects/{obj.rid}/properties/email/provenance", headers=CAROL)
    assert forbidden.status_code == 403

    hidden_property = client.get(f"/objects/{obj.rid}/properties/riskScore/provenance", headers=ALICE)
    assert hidden_property.status_code == 403


def test_mapping_materialization_requires_quality_decisions_before_writes() -> None:
    source_key = "hr.materialize.noquality"
    batch_key = "hr.materialize.noquality.1"
    rule_version = "quality.missing"
    mapping_id = "hr_people_noquality_v1"
    _land_people_batch(source_key, batch_key, "E-NQ")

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

    assert response.json()["status"] == "denied"
    assert "quality decisions" in response.json()["reason"]
    assert _objects_for_mapping(mapping_id) == []


def test_mapping_materialization_inherits_ontology_property_high_water_when_classification_is_omitted() -> None:
    source_key = "hr.materialize.highwater"
    batch_key = "hr.materialize.highwater.1"
    rule_version = "quality.highwater"
    mapping_id = "hr_people_highwater_v1"
    _land_people_batch(source_key, batch_key, "E-HW")
    quality = client.post(
        "/actions/mapping.evaluate_quality/invoke",
        json=_quality_payload(batch_key, rule_version),
        headers=BOB,
    )
    assert quality.json()["status"] == "applied"
    mapping = _person_mapping(source_key, mapping_id)
    mapping["properties"]["salaryBand"] = {"from": "$.department", "write_mode": "pipeline-backed"}

    response = client.post(
        "/actions/mapping.materialize/invoke",
        json={"input": {"batch_key": batch_key, "rule_version": rule_version, "mapping": mapping}},
        headers=BOB,
    )

    assert response.json()["status"] == "applied"
    objects = _objects_for_mapping(mapping_id)
    assert len(objects) == 1
    assert objects[0].security["classification"] == "confidential"


def test_mapping_materialization_rejects_non_landed_batches() -> None:
    source_key = "hr.materialize.rejected"
    batch_key = "hr.materialize.rejected.1"
    rule_version = "quality.rejected"
    mapping_id = "hr_people_rejected_v1"
    _land_people_batch(source_key, batch_key, "E-REJ")
    quality = client.post(
        "/actions/mapping.evaluate_quality/invoke",
        json=_quality_payload(batch_key, rule_version),
        headers=BOB,
    )
    assert quality.json()["status"] == "applied"
    with SessionLocal() as db:
        batch = db.get(RawBatchModel, batch_key)
        assert batch is not None
        batch.status = "rejected"
        db.commit()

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

    assert response.json()["status"] == "denied"
    assert "landed raw batch" in response.json()["reason"]
    assert _objects_for_mapping(mapping_id) == []


def test_mapping_materialization_resolves_existing_object_by_strong_primary_key() -> None:
    source_key = "hr.materialize.strongid"
    batch_key = "hr.materialize.strongid.1"
    rule_version = "quality.strongid"
    mapping_id = "hr_people_strongid_v1"
    created = client.post(
        "/sources",
        json={
            "key": source_key,
            "kind": "csv",
            "display_name": source_key,
            "config": {"path": "people.csv"},
        },
        headers=BOB,
    )
    assert created.status_code in {201, 409}
    landed = client.post(
        f"/sources/{source_key}/raw-batches",
        json={
            "batch_key": batch_key,
            "rows": [
                {
                    "employee_id": "E10086",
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
        json=_quality_payload(batch_key, rule_version),
        headers=BOB,
    )
    assert quality.json()["status"] == "applied"
    with SessionLocal() as db:
        before = (
            db.execute(select(ObjectModel).where(ObjectModel.tenant_key == "default", ObjectModel.type == "Person"))
            .scalars()
            .all()
        )
        before_matches = [row for row in before if row.primary_key == {"employee_id": "E10086"}]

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
    assert response.json()["edits"] == []
    with SessionLocal() as db:
        after = (
            db.execute(select(ObjectModel).where(ObjectModel.tenant_key == "default", ObjectModel.type == "Person"))
            .scalars()
            .all()
        )
        after_matches = [row for row in after if row.primary_key == {"employee_id": "E10086"}]
    assert [row.rid for row in before_matches] == ["ri.person.zhangwei"]
    assert [row.rid for row in after_matches] == ["ri.person.zhangwei"]
    assert _objects_for_mapping(mapping_id) == []
