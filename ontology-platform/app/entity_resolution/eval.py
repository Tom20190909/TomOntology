from __future__ import annotations

from typing import Any

REVIEW_THRESHOLD = 0.50
PRECISION_THRESHOLD = 0.80
RECALL_THRESHOLD = 0.80

EVAL_CASES: list[dict[str, Any]] = [
    {
        "id": "same-email-with-graph-context",
        "confidence": 0.95,
        "relation": "possibly_same_as",
        "expected_candidate": True,
    },
    {
        "id": "same-email-review",
        "confidence": 0.85,
        "relation": "possibly_same_as",
        "expected_candidate": True,
    },
    {
        "id": "low-signal-non-match",
        "confidence": 0.35,
        "relation": "possibly_same_as",
        "expected_candidate": False,
    },
    {
        "id": "conflicting-evidence-non-match",
        "confidence": 0.45,
        "relation": "conflicts_with",
        "expected_candidate": False,
    },
]


def run_entity_resolution_eval(cases: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    evaluated_cases = [_evaluate_case(case) for case in (cases or EVAL_CASES)]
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


def _evaluate_case(case: dict[str, Any]) -> dict[str, Any]:
    relation = str(case.get("relation", "possibly_same_as"))
    confidence = float(case.get("confidence", 0.0))
    predicted_candidate = relation != "conflicts_with" and confidence >= REVIEW_THRESHOLD
    return {
        **case,
        "predicted_candidate": predicted_candidate,
        "threshold": REVIEW_THRESHOLD,
    }
