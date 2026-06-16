from __future__ import annotations

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import models  # noqa: F401
from app.db import Base, SessionLocal, init_db
from app.mapping.validate import MappingValidationError, validate_mapping
from app.models import ObjectTypeModel, PropertyTypeModel, SourceRegistryModel
from app.seed.access_risk import seed

init_db()
with SessionLocal() as _db:
    seed(_db)


def _ensure_source(key: str = "hr.csv.employees") -> None:
    with SessionLocal() as db:
        if db.get(SourceRegistryModel, key) is None:
            db.add(
                SourceRegistryModel(
                    key=key,
                    kind="csv",
                    display_name="HR CSV Employees",
                    config={"path": "employees.csv"},
                    classification="internal",
                    created_by="test",
                )
            )
            db.commit()


def _valid_mapping() -> dict:
    return {
        "id": "hr_employee_v1",
        "source": "hr.csv.employees",
        "target_type": "Person",
        "primary_key": {"employee_id": "$.employee_id"},
        "properties": {
            "name": {"from": "$.full_name", "write_mode": "pipeline-backed", "classification": "internal"},
            "email": {"from": "$.email", "write_mode": "pipeline-backed", "classification": "internal"},
            "salaryBand": {"from": "$.band", "write_mode": "pipeline-backed", "classification": "confidential"},
        },
        "links": [
            {
                "type": "accessedAsset",
                "target_type": "Asset",
                "target_key": {"system": "$.asset_system"},
            }
        ],
    }


def test_mapping_validator_accepts_valid_pipeline_mapping() -> None:
    _ensure_source()
    with SessionLocal() as db:
        result = validate_mapping(db, _valid_mapping())

    assert result.mapping_id == "hr_employee_v1"
    assert result.source == "hr.csv.employees"
    assert result.target_type == "Person"
    assert result.property_count == 3
    assert result.link_count == 1


def test_mapping_validator_rejects_unknown_source_target_property_and_link() -> None:
    _ensure_source()
    cases = [
        ("unknown source", dict(_valid_mapping(), source="missing.source")),
        ("unknown target_type", dict(_valid_mapping(), target_type="MissingType")),
        ("unknown property", dict(_valid_mapping(), properties={"missing": {"from": "$.missing"}})),
        ("unknown link", dict(_valid_mapping(), links=[{"type": "missingLink", "target_type": "Asset"}])),
    ]

    with SessionLocal() as db:
        for label, mapping in cases:
            try:
                validate_mapping(db, mapping)
            except MappingValidationError as exc:
                assert exc.errors, label
            else:
                raise AssertionError(f"expected validation error for {label}")


def test_mapping_validator_enforces_write_mode_hard_constraints() -> None:
    _ensure_source()
    derived_mapping = _valid_mapping()
    derived_mapping["properties"] = {
        "riskScore": {"from": "$.risk_score", "write_mode": "pipeline-backed", "classification": "confidential"}
    }
    action_backed_mapping = dict(_valid_mapping(), target_type="RiskFinding")
    action_backed_mapping["primary_key"] = {"finding_id": "$.finding_id"}
    action_backed_mapping["properties"] = {
        "status": {"from": "$.status", "write_mode": "pipeline-backed", "classification": "internal"}
    }

    with SessionLocal() as db:
        for mapping in (derived_mapping, action_backed_mapping):
            try:
                validate_mapping(db, mapping)
            except MappingValidationError as exc:
                assert any("write_mode" in error for error in exc.errors)
            else:
                raise AssertionError("expected write_mode validation error")


def test_mapping_validator_rejects_classification_lowering_and_missing_primary_key() -> None:
    _ensure_source()
    lowered = _valid_mapping()
    lowered["properties"] = {
        "salaryBand": {"from": "$.band", "write_mode": "pipeline-backed", "classification": "internal"}
    }
    missing_pk = _valid_mapping()
    missing_pk["primary_key"] = {}

    with SessionLocal() as db:
        for mapping in (lowered, missing_pk):
            try:
                validate_mapping(db, mapping)
            except MappingValidationError as exc:
                assert exc.errors
            else:
                raise AssertionError("expected validation error")


def test_mapping_validator_uses_source_classification_as_high_water_mark() -> None:
    source_key = "hr.csv.secret"
    _ensure_source(source_key)
    with SessionLocal() as db:
        source = db.get(SourceRegistryModel, source_key)
        assert source is not None
        source.classification = "secret"
        db.commit()

    lowered = _valid_mapping()
    lowered["source"] = source_key
    lowered["properties"] = {
        "name": {"from": "$.full_name", "write_mode": "pipeline-backed", "classification": "internal"}
    }
    allowed = _valid_mapping()
    allowed["source"] = source_key
    allowed["properties"] = {
        "name": {"from": "$.full_name", "write_mode": "pipeline-backed", "classification": "secret"}
    }

    with SessionLocal() as db:
        try:
            validate_mapping(db, lowered)
        except MappingValidationError as exc:
            assert any("classification" in error for error in exc.errors)
        else:
            raise AssertionError("expected source high-water classification validation error")
        assert validate_mapping(db, allowed).property_count == 1


def test_mapping_validator_does_not_autoflush_pending_writes() -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    session_factory = sessionmaker(bind=engine, autoflush=True, expire_on_commit=False, future=True)
    with session_factory() as db:
        seed(db)
        db.add(
            SourceRegistryModel(
                key="hr.csv.employees",
                kind="csv",
                display_name="HR CSV Employees",
                config={"path": "employees.csv"},
                classification="internal",
                created_by="test",
            )
        )
        db.commit()
        pending = ObjectTypeModel(key="PendingType", display_name="Pending Type", definition={})
        db.add(pending)

        validate_mapping(db, _valid_mapping())

        assert pending in db.new


def test_mapping_validator_rejects_unknown_ontology_property_classification() -> None:
    _ensure_source()
    with SessionLocal() as db:
        prop = db.execute(
            db.query(PropertyTypeModel)
            .filter(
                PropertyTypeModel.object_type_key == "Person",
                PropertyTypeModel.key == "name",
            )
            .statement
        ).scalar_one()
        prop.classification = "topsecret"
        db.commit()

    mapping = _valid_mapping()
    mapping["properties"] = {
        "name": {"from": "$.full_name", "write_mode": "pipeline-backed", "classification": "secret"}
    }

    try:
        with SessionLocal() as db:
            validate_mapping(db, mapping)
    except MappingValidationError as exc:
        assert any("ontology classification" in error for error in exc.errors)
    else:
        raise AssertionError("expected unknown ontology classification validation error")
    finally:
        with SessionLocal() as db:
            prop = db.execute(
                db.query(PropertyTypeModel)
                .filter(
                    PropertyTypeModel.object_type_key == "Person",
                    PropertyTypeModel.key == "name",
                )
                .statement
            ).scalar_one()
            prop.classification = "internal"
            db.commit()
