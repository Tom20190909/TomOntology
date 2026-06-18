from __future__ import annotations

from typing import Any

from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from app.models import LinkModel, ObjectModel

EMAIL_EXACT_WEIGHT = 0.65
DEPARTMENT_EXACT_WEIGHT = 0.15
STATUS_EXACT_WEIGHT = 0.05
SHARED_LINK_WEIGHT = 0.10
SUPERSESSION_POINTER_WEIGHT = 0.20
TERMINAL_CONFLICT_STATUSES = {"terminated", "disabled", "deleted"}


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
    if _has_supersession_pointer(left_rid, right_rid, left_properties, right_properties):
        features["supersession_pointer"] = SUPERSESSION_POINTER_WEIGHT
        evidence["supersession"] = {"pointer": "mergedInto"}
    confidence = min(round(sum(features.values()), 4), 0.99)
    relation = _relation(left_rid, right_rid, left_properties, right_properties, confidence)
    if relation == "conflicts_with":
        confidence = min(confidence, 0.45)
        evidence["conflict"] = {"status": True}
    return {
        "object_type": target_type,
        "left_rid": left_rid,
        "right_rid": right_rid,
        "match_kind": "weak",
        "relation": relation,
        "confidence": confidence,
        "reason": {"field": "email", "strategy": "same_normalized_email"},
        "features": features,
        "evidence": evidence,
        "score_band": _score_band(confidence, relation),
        "match_version": "weak-email-v1",
    }


def _probabilistic_identity_features(
    left_properties: dict[str, Any],
    right_properties: dict[str, Any],
) -> tuple[dict[str, float], dict[str, Any]]:
    features = {}
    email_match = _same_string_value(left_properties, right_properties, "email")
    department_match = _same_string_value(left_properties, right_properties, "department")
    status_match = _same_string_value(left_properties, right_properties, "status")
    if email_match:
        features["email_exact"] = EMAIL_EXACT_WEIGHT
    if department_match:
        features["department_exact"] = DEPARTMENT_EXACT_WEIGHT
    if status_match:
        features["status_exact"] = STATUS_EXACT_WEIGHT
    return features, {
        "probabilistic": {
            "email": {"matched": email_match, "strategy": "same_normalized_email", "weight": EMAIL_EXACT_WEIGHT},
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
    left_links = (
        select(LinkModel.link_type.label("link_type"), LinkModel.to_rid.label("to_rid"))
        .where(LinkModel.from_rid == left_rid)
        .subquery()
    )
    right_links = (
        select(LinkModel.link_type.label("link_type"), LinkModel.to_rid.label("to_rid"))
        .where(LinkModel.from_rid == right_rid)
        .subquery()
    )
    rows = db.execute(
        select(left_links.c.link_type, left_links.c.to_rid)
        .join(
            right_links,
            and_(
                right_links.c.link_type == left_links.c.link_type,
                right_links.c.to_rid == left_links.c.to_rid,
            ),
        )
        .join(ObjectModel, ObjectModel.rid == left_links.c.to_rid)
        .where(ObjectModel.tenant_key == left.tenant_key, ObjectModel.deleted.is_(False))
        .order_by(left_links.c.link_type, left_links.c.to_rid)
    ).all()
    return [{"link_type": str(link_type), "to_rid": str(to_rid)} for link_type, to_rid in rows]


def _same_string_value(left_properties: dict[str, Any], right_properties: dict[str, Any], key: str) -> bool:
    left = left_properties.get(key)
    right = right_properties.get(key)
    return isinstance(left, str) and isinstance(right, str) and left.strip().lower() == right.strip().lower()


def _relation(
    left_rid: str,
    right_rid: str,
    left_properties: dict[str, Any],
    right_properties: dict[str, Any],
    confidence: float,
) -> str:
    if _has_status_conflict(left_properties, right_properties):
        return "conflicts_with"
    if _has_supersession_pointer(left_rid, right_rid, left_properties, right_properties):
        return "supersedes"
    if confidence >= 0.92:
        return "same_as"
    return "possibly_same_as"


def _has_supersession_pointer(
    left_rid: str,
    right_rid: str,
    left_properties: dict[str, Any],
    right_properties: dict[str, Any],
) -> bool:
    return right_properties.get("mergedInto") == left_rid or left_properties.get("mergedInto") == right_rid


def _has_status_conflict(left_properties: dict[str, Any], right_properties: dict[str, Any]) -> bool:
    left_status = _normalized_string(left_properties.get("status"))
    right_status = _normalized_string(right_properties.get("status"))
    if left_status is None or right_status is None or left_status == right_status:
        return False
    return (left_status == "active" and right_status in TERMINAL_CONFLICT_STATUSES) or (
        right_status == "active" and left_status in TERMINAL_CONFLICT_STATUSES
    )


def _normalized_string(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip().lower()
    return normalized or None


def _score_band(confidence: float, relation: str) -> str:
    if relation == "conflicts_with":
        return "reject"
    if relation in {"same_as", "supersedes"}:
        return "auto"
    if confidence >= 0.92:
        return "auto"
    if confidence >= 0.5:
        return "review"
    return "reject"
