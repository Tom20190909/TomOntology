from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.db import SessionLocal
from app.entity_resolution.scoring import build_identity_candidate

REVIEW_THRESHOLD = 0.50
PRECISION_THRESHOLD = 0.80
RECALL_THRESHOLD = 0.80

EVAL_CASES: list[dict[str, Any]] = [
    {
        "id": "same-email-review",
        "left_rid": "eval.same.left",
        "right_rid": "eval.same.right",
        "left_properties": {"email": "same@example.test", "department": "sales", "status": "active"},
        "right_properties": {"email": " same@example.test ", "department": "sales", "status": "active"},
        "expected_candidate": True,
    },
    {
        "id": "different-email-non-match",
        "left_rid": "eval.diff.left",
        "right_rid": "eval.diff.right",
        "left_properties": {"email": "left@example.test", "department": "sales", "status": "active"},
        "right_properties": {"email": "right@example.test", "department": "finance", "status": "active"},
        "expected_candidate": False,
    },
    {
        "id": "conflicting-evidence-non-match",
        "left_rid": "eval.conflict.left",
        "right_rid": "eval.conflict.right",
        "left_properties": {"email": "conflict@example.test", "department": "sales", "status": "active"},
        "right_properties": {"email": "conflict@example.test", "department": "sales", "status": "terminated"},
        "expected_candidate": False,
    },
    {
        "id": "supersession-terminal-conflict",
        "left_rid": "eval.supersession.left",
        "right_rid": "eval.supersession.right",
        "left_properties": {"email": "merge-conflict@example.test", "department": "sales", "status": "active"},
        "right_properties": {
            "email": "merge-conflict@example.test",
            "department": "sales",
            "status": "terminated",
            "mergedInto": "eval.supersession.left",
        },
        "expected_candidate": False,
    },
]


def run_entity_resolution_eval(
    cases: list[dict[str, Any]] | None = None,
    db: Session | None = None,
) -> dict[str, Any]:
    if db is not None:
        return _run_entity_resolution_eval(db, cases or EVAL_CASES)
    with SessionLocal() as owned_db:
        return _run_entity_resolution_eval(owned_db, cases or EVAL_CASES)


def _run_entity_resolution_eval(db: Session, cases: list[dict[str, Any]]) -> dict[str, Any]:
    evaluated_cases = [_evaluate_case(db, case) for case in cases]
    true_positive = sum(1 for case in evaluated_cases if case["predicted_candidate"] and case["expected_candidate"])
    false_positive = sum(
        1 for case in evaluated_cases if case["predicted_candidate"] and not case["expected_candidate"]
    )
    false_negative = sum(
        1 for case in evaluated_cases if not case["predicted_candidate"] and case["expected_candidate"]
    )
    true_negative = sum(
        1 for case in evaluated_cases if not case["predicted_candidate"] and not case["expected_candidate"]
    )
    precision = true_positive / (true_positive + false_positive) if true_positive + false_positive else 1.0
    recall = true_positive / (true_positive + false_negative) if true_positive + false_negative else 1.0
    return {
        "passed": precision >= PRECISION_THRESHOLD and recall >= RECALL_THRESHOLD,
        "precision": precision,
        "recall": recall,
        "precision_threshold": PRECISION_THRESHOLD,
        "recall_threshold": RECALL_THRESHOLD,
        "cases_total": len(evaluated_cases),
        "true_positive": true_positive,
        "false_positive": false_positive,
        "false_negative": false_negative,
        "true_negative": true_negative,
        "cases": evaluated_cases,
    }


def _evaluate_case(db: Session, case: dict[str, Any]) -> dict[str, Any]:
    candidate = build_identity_candidate(
        db,
        "Person",
        str(case["left_rid"]),
        str(case["right_rid"]),
        dict(case["left_properties"]),
        dict(case["right_properties"]),
    )
    relation = str(candidate["relation"])
    confidence = float(candidate["confidence"])
    predicted_candidate = relation != "conflicts_with" and confidence >= REVIEW_THRESHOLD
    return {
        **case,
        "observed_relation": relation,
        "observed_confidence": confidence,
        "predicted_candidate": predicted_candidate,
        "threshold": REVIEW_THRESHOLD,
    }
