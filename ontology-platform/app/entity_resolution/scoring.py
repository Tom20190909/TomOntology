from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import LinkModel, ObjectModel

EMAIL_EXACT_WEIGHT = 0.65
DEPARTMENT_EXACT_WEIGHT = 0.15
STATUS_EXACT_WEIGHT = 0.05
SHARED_LINK_WEIGHT = 0.10


def build_identity_candidate(
    db: Session,
    target_type: str,
    left_rid: str,
    right_rid: str,
    left_properties: dict[str, Any],
    right_properties: dict[str, Any],
) -> dict[str, Any]:
    features, evidence = _probabilistic_identity_features(left_properties, right_properties)
    shared_links = _shared_outgoing_links(db, left_rid, right_rid)
    if shared_links:
        features["shared_link_count"] = SHARED_LINK_WEIGHT
    evidence["graph_context"] = {"shared_links": shared_links}
    confidence = min(round(sum(features.values()), 4), 0.99)
    return {
        "object_type": target_type,
        "left_rid": left_rid,
        "right_rid": right_rid,
        "match_kind": "weak",
        "relation": "possibly_same_as",
        "confidence": confidence,
        "reason": {"field": "email", "strategy": "same_normalized_email"},
        "features": features,
        "evidence": evidence,
        "score_band": _score_band(confidence),
        "match_version": "weak-email-v1",
    }


def _probabilistic_identity_features(
    left_properties: dict[str, Any],
    right_properties: dict[str, Any],
) -> tuple[dict[str, float], dict[str, Any]]:
    features = {"email_exact": EMAIL_EXACT_WEIGHT}
    department_match = _same_string_value(left_properties, right_properties, "department")
    status_match = _same_string_value(left_properties, right_properties, "status")
    if department_match:
        features["department_exact"] = DEPARTMENT_EXACT_WEIGHT
    if status_match:
        features["status_exact"] = STATUS_EXACT_WEIGHT
    return features, {
        "probabilistic": {
            "email": {"strategy": "same_normalized_email", "weight": EMAIL_EXACT_WEIGHT},
            "department": {"matched": department_match, "weight": DEPARTMENT_EXACT_WEIGHT},
            "status": {"matched": status_match, "weight": STATUS_EXACT_WEIGHT},
        },
        "graph_context": {"shared_links": []},
    }


def _shared_outgoing_links(db: Session, left_rid: str, right_rid: str) -> list[dict[str, str]]:
    left = db.get(ObjectModel, left_rid)
    right = db.get(ObjectModel, right_rid)
    if left is None or right is None or left.tenant_key != right.tenant_key:
        return []
    left_links = {
        (link.link_type, link.to_rid)
        for link in db.execute(select(LinkModel).where(LinkModel.from_rid == left_rid)).scalars()
    }
    right_links = {
        (link.link_type, link.to_rid)
        for link in db.execute(select(LinkModel).where(LinkModel.from_rid == right_rid)).scalars()
    }
    return [
        {"link_type": link_type, "to_rid": to_rid} for link_type, to_rid in sorted(left_links.intersection(right_links))
    ]


def _same_string_value(left_properties: dict[str, Any], right_properties: dict[str, Any], key: str) -> bool:
    left = left_properties.get(key)
    right = right_properties.get(key)
    return isinstance(left, str) and isinstance(right, str) and left.strip().lower() == right.strip().lower()


def _score_band(confidence: float) -> str:
    if confidence >= 0.92:
        return "auto"
    if confidence >= 0.5:
        return "review"
    return "reject"
