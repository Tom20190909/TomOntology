from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.policy import CLASSIFICATION_RANK
from app.models import LinkTypeModel, ObjectTypeModel, PropertyTypeModel, SourceRegistryModel


class MappingValidationError(ValueError):
    def __init__(self, errors: list[str]) -> None:
        self.errors = errors
        super().__init__("; ".join(errors))


@dataclass(frozen=True)
class MappingValidationResult:
    mapping_id: str
    source: str
    target_type: str
    property_count: int
    link_count: int


def validate_mapping(db: Session, mapping: dict[str, Any]) -> MappingValidationResult:
    with db.no_autoflush:
        errors: list[str] = []
        mapping_id = _required_str(mapping, "id", errors)
        source_key = _required_str(mapping, "source", errors)
        target_type = _required_str(mapping, "target_type", errors)

        source = db.get(SourceRegistryModel, source_key) if source_key else None
        if source_key and source is None:
            errors.append(f"source not registered: {source_key}")
        elif source is not None and source.classification not in CLASSIFICATION_RANK:
            errors.append(f"source classification is unknown: {source.classification}")
        target = db.get(ObjectTypeModel, target_type) if target_type else None
        if target_type and target is None:
            errors.append(f"target_type not found: {target_type}")

        primary_key = mapping.get("primary_key")
        if not isinstance(primary_key, dict) or not primary_key:
            errors.append("primary_key must be a non-empty mapping")
        elif any(not isinstance(key, str) or not isinstance(value, str) for key, value in primary_key.items()):
            errors.append("primary_key entries must map string keys to source expressions")

        properties = mapping.get("properties", {})
        if not isinstance(properties, dict):
            errors.append("properties must be a mapping")
            properties = {}
        if target is not None:
            _validate_properties(db, target_type, properties, source.classification if source else "internal", errors)

        links = mapping.get("links", [])
        if not isinstance(links, list):
            errors.append("links must be a list")
            links = []
        if target is not None:
            _validate_links(db, target_type, links, errors)

        if errors:
            raise MappingValidationError(errors)
        return MappingValidationResult(
            mapping_id=mapping_id,
            source=source_key,
            target_type=target_type,
            property_count=len(properties),
            link_count=len(links),
        )


def _required_str(mapping: dict[str, Any], key: str, errors: list[str]) -> str:
    value = mapping.get(key)
    if not isinstance(value, str) or not value:
        errors.append(f"{key} is required")
        return ""
    return value


def _validate_properties(
    db: Session,
    target_type: str,
    properties: dict[str, Any],
    source_classification: str,
    errors: list[str],
) -> None:
    rows = db.execute(select(PropertyTypeModel).where(PropertyTypeModel.object_type_key == target_type)).scalars().all()
    property_types = {row.key: row for row in rows}
    for property_key, spec in properties.items():
        property_type = property_types.get(property_key)
        if property_type is None:
            errors.append(f"property not found on {target_type}: {property_key}")
            continue
        if property_type.classification not in CLASSIFICATION_RANK:
            errors.append(
                f"property {target_type}.{property_key} ontology classification is unknown: "
                f"{property_type.classification}"
            )
            continue
        if property_type.write_mode != "pipeline-backed":
            errors.append(f"property {target_type}.{property_key} has write_mode {property_type.write_mode}")
            continue
        if not isinstance(spec, dict):
            errors.append(f"property {property_key} mapping must be an object")
            continue
        if not isinstance(spec.get("from"), str) or not spec.get("from"):
            errors.append(f"property {property_key} requires from expression")
        if spec.get("write_mode", "pipeline-backed") != "pipeline-backed":
            errors.append(f"property {property_key} mapping write_mode must be pipeline-backed")
        classification = spec.get("classification", property_type.classification)
        if not isinstance(classification, str):
            errors.append(f"property {property_key} classification must be a string")
        elif classification not in CLASSIFICATION_RANK:
            errors.append(f"property {property_key} classification is unknown: {classification}")
        elif _rank(classification) < max(_rank(property_type.classification), _rank(source_classification)):
            errors.append(
                f"property {property_key} classification cannot be lower than " f"source/property high-water mark"
            )


def _validate_links(db: Session, source_type: str, links: list[Any], errors: list[str]) -> None:
    for index, link in enumerate(links):
        if not isinstance(link, dict):
            errors.append(f"link {index} must be an object")
            continue
        link_key = link.get("type")
        if not isinstance(link_key, str) or not link_key:
            errors.append(f"link {index} type is required")
            continue
        link_type = db.get(LinkTypeModel, link_key)
        if link_type is None:
            errors.append(f"link_type not found: {link_key}")
            continue
        if link_type.from_type != source_type:
            errors.append(f"link {link_key} cannot originate from {source_type}")
        target_type = link.get("target_type")
        if target_type != link_type.to_type:
            errors.append(f"link {link_key} target_type must be {link_type.to_type}")
        target_key = link.get("target_key")
        if not isinstance(target_key, dict) or not target_key:
            errors.append(f"link {link_key} target_key must be a non-empty mapping")


def _rank(classification: str) -> int:
    return CLASSIFICATION_RANK[classification]
