"""Policy Engine (V3 ch.5) — minimal but structurally honest.

Two layers, intersected (AND):
  * Mandatory markings: classification level (only narrows) + compartments.
  * Discretionary grants: role-based access per ObjectType / Action.

Also exposes the *high-water mark* helper used by derived properties so a
derived fact inherits the strictest classification of its inputs.

These are pure functions (no DB) so they can be embedded inside ObjectSet
evaluation (predicate pushdown happens at the call sites) and Action invocation.
"""

from __future__ import annotations

from app.schemas import Actor

CLASSIFICATION_RANK = {"public": 0, "internal": 1, "confidential": 2, "secret": 3}

# Discretionary grants: which roles may see which ObjectTypes.
# In production this is policy-as-code (Cedar/Rego); here it is a config map.
ROLE_OBJECT_GRANTS: dict[str, set[str]] = {
    "admin": {"*"},
    "security-analyst": {"Person", "Asset", "AccessGrant", "AccessEvent", "RiskFinding"},
    "auditor": {"AccessEvent", "RiskFinding"},
}

# Which roles may perform which actions.
ROLE_ACTION_GRANTS: dict[str, set[str]] = {
    "admin": {"*"},
    "security-analyst": {"risk.mark_false_positive", "access.request_review"},
    "security-admin": {"asset.revoke_access", "risk.mark_false_positive", "access.request_review"},
}


def _rank(level: str) -> int:
    return CLASSIFICATION_RANK.get(level, 1)


def high_water_mark(levels: list[str]) -> str:
    """Strictest classification among inputs (used for derived/aggregated facts)."""
    if not levels:
        return "internal"
    strictest = max(levels, key=_rank)
    return strictest


def _mandatory_ok(actor: Actor, classification: str, compartments: list[str]) -> bool:
    if _rank(actor.clearance) < _rank(classification):
        return False
    # Subject must hold every compartment marking on the resource.
    return all(c in actor.compartments for c in compartments)


def _discretionary_object_ok(actor: Actor, object_type: str) -> bool:
    for role in actor.roles:
        grants = ROLE_OBJECT_GRANTS.get(role, set())
        if "*" in grants or object_type in grants:
            return True
    return False


def can_see_object(actor: Actor, object_type: str, security: dict) -> bool:
    classification = security.get("classification", "internal")
    compartments = security.get("compartments", [])
    return _mandatory_ok(actor, classification, compartments) and _discretionary_object_ok(actor, object_type)


def redact_properties(actor: Actor, properties: dict, property_classifications: dict[str, str]) -> tuple[dict, int]:
    """Drop properties whose classification exceeds the actor's clearance.

    Returns (visible_properties, redaction_count). We never leak the value of a
    hidden property; we simply omit it (and count it so pagination/UX can note it).
    """
    visible, redactions = {}, 0
    for name, value in properties.items():
        level = property_classifications.get(name, "internal")
        if _rank(actor.clearance) >= _rank(level):
            visible[name] = value
        else:
            redactions += 1
    return visible, redactions


def can_perform_action(actor: Actor, action_key: str) -> bool:
    for role in actor.roles:
        grants = ROLE_ACTION_GRANTS.get(role, set())
        if "*" in grants or action_key in grants:
            return True
    return False
