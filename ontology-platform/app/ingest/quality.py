"""Raw landing quality rules.

Quality evaluation is deliberately read-only: it classifies landed rows and
returns append-only decisions for the Edit Engine to persist.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any, Literal

from app.models import RawRowModel

DecisionStatus = Literal["clean", "quarantined", "rejected"]
OnFail = Literal["quarantine", "reject"]


def _require_string(rule: dict[str, Any], key: str) -> str:
    value = rule.get(key)
    if not isinstance(value, str) or not value:
        raise ValueError(f"quality rule requires non-empty {key}")
    return value


def _on_fail(rule: dict[str, Any]) -> OnFail:
    value = rule.get("on_fail")
    if value == "quarantine" or value == "reject":
        return value
    raise ValueError("quality rule on_fail must be quarantine or reject")


def _fails(row_data: dict[str, Any], rule: dict[str, Any]) -> bool:
    field = _require_string(rule, "field")
    kind = _require_string(rule, "rule")
    value = row_data.get(field)

    if kind == "not_null":
        return value is None or value == ""
    if kind == "matches":
        pattern = _require_string(rule, "pattern")
        if not isinstance(value, str):
            return True
        try:
            return re.search(pattern, value) is None
        except re.error as exc:
            raise ValueError(f"invalid quality rule pattern for {field}: {exc}") from exc
    raise ValueError(f"unsupported quality rule: {kind}")


def _status_for(failed_rules: list[dict[str, str]]) -> DecisionStatus:
    if any(rule["on_fail"] == "reject" for rule in failed_rules):
        return "rejected"
    if failed_rules:
        return "quarantined"
    return "clean"


def evaluate_quality_rules(rows: Sequence[RawRowModel], rules: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not rules:
        raise ValueError("quality rules are required")

    decisions: list[dict[str, Any]] = []
    for row in rows:
        failed: list[dict[str, str]] = []
        for rule in rules:
            on_fail = _on_fail(rule)
            if _fails(row.data, rule):
                failed.append(
                    {
                        "field": _require_string(rule, "field"),
                        "rule": _require_string(rule, "rule"),
                        "on_fail": on_fail,
                    }
                )
        decisions.append(
            {
                "row_id": row.id,
                "row_ordinal": row.ordinal,
                "status": _status_for(failed),
                "failed_rules": failed,
            }
        )
    return decisions
