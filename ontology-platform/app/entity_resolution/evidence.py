from __future__ import annotations

from typing import Any


def graph_target_rids(evidence: dict[str, Any]) -> set[str]:
    return {
        str(item["to_rid"])
        for item in _shared_links(evidence)
        if isinstance(item, dict) and isinstance(item.get("to_rid"), str)
    }


def sanitize_candidate_evidence(
    evidence: dict[str, Any],
    visible_graph_targets: set[str] | None = None,
) -> dict[str, Any]:
    sanitized: dict[str, Any] = {
        "probabilistic": _sanitize_probabilistic(evidence.get("probabilistic")),
        "graph_context": {"shared_links": _sanitize_shared_links(evidence, visible_graph_targets)},
    }
    conflict = _sanitize_conflict(evidence.get("conflict"))
    if conflict:
        sanitized["conflict"] = conflict
    supersession = _sanitize_supersession(evidence.get("supersession"))
    if supersession:
        sanitized["supersession"] = supersession
    return sanitized


def _sanitize_probabilistic(value: Any) -> dict[str, dict[str, bool | float | str]]:
    if not isinstance(value, dict):
        return {}
    sanitized: dict[str, dict[str, bool | float | str]] = {}
    for feature_key, feature_evidence in value.items():
        if not isinstance(feature_key, str) or not isinstance(feature_evidence, dict):
            continue
        safe_feature: dict[str, bool | float | str] = {}
        matched = feature_evidence.get("matched")
        if isinstance(matched, bool):
            safe_feature["matched"] = matched
        strategy = feature_evidence.get("strategy")
        if isinstance(strategy, str):
            safe_feature["strategy"] = strategy
        weight = feature_evidence.get("weight")
        if isinstance(weight, int | float) and not isinstance(weight, bool):
            safe_feature["weight"] = float(weight)
        if safe_feature:
            sanitized[feature_key] = safe_feature
    return sanitized


def _sanitize_shared_links(
    evidence: dict[str, Any],
    visible_graph_targets: set[str] | None,
) -> list[dict[str, str]]:
    safe_links: list[dict[str, str]] = []
    for item in _shared_links(evidence):
        if not isinstance(item, dict):
            continue
        link_type = item.get("link_type")
        to_rid = item.get("to_rid")
        if not isinstance(link_type, str) or not isinstance(to_rid, str):
            continue
        if visible_graph_targets is not None and to_rid not in visible_graph_targets:
            continue
        safe_links.append({"link_type": link_type, "to_rid": to_rid})
    return safe_links


def _shared_links(evidence: dict[str, Any]) -> list[Any]:
    graph_context = evidence.get("graph_context")
    if not isinstance(graph_context, dict):
        return []
    shared_links = graph_context.get("shared_links")
    if not isinstance(shared_links, list):
        return []
    return shared_links


def _sanitize_conflict(value: Any) -> dict[str, bool]:
    if not isinstance(value, dict):
        return {}
    status = value.get("status")
    return {"status": status} if isinstance(status, bool) else {}


def _sanitize_supersession(value: Any) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    pointer = value.get("pointer")
    return {"pointer": pointer} if pointer == "mergedInto" else {}
