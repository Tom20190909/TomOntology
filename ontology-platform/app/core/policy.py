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

import json
from dataclasses import dataclass
from typing import Any

from sqlalchemy import and_, bindparam, func, select, text
from sqlalchemy.orm import Session

from app.core.tracing import tracer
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
    "security-admin": {
        "asset.revoke_access",
        "risk.mark_false_positive",
        "access.request_review",
        "rule.evaluate_access_risk",
    },
}

ROLE_FUNCTION_GRANTS: dict[str, set[str]] = {
    "admin": {"*"},
}


@dataclass(frozen=True)
class ObjectVisibilityPredicate:
    """Query-time visibility envelope for ObjectSet evaluation."""

    allowed: bool
    tenant_key: str
    max_classification_rank: int
    compartments: set[str]
    object_types: set[str] | None = None

    def to_sqlalchemy(self, dialect_name: str = "sqlite") -> Any | bool:
        if not self.allowed:
            return False

        from app.models import ObjectModel

        visible_levels = [level for level, rank in CLASSIFICATION_RANK.items() if rank <= self.max_classification_rank]
        clauses: list[Any] = [
            ObjectModel.tenant_key == self.tenant_key,
            func.coalesce(ObjectModel.security["classification"].as_string(), "internal").in_(visible_levels),
        ]
        if self.object_types is not None:
            clauses.append(ObjectModel.type.in_(self.object_types))
        clauses.append(self._compartments_clause(dialect_name))
        return and_(*clauses)

    def _compartments_clause(self, dialect_name: str) -> Any:
        actor_compartments = tuple(sorted(self.compartments)) or ("__no_compartment__",)
        if dialect_name == "postgresql":
            return text(
                "COALESCE(obj.security->'compartments', '[]'::jsonb) <@ CAST(:actor_compartments AS jsonb)"
            ).bindparams(actor_compartments=json.dumps(sorted(self.compartments)))
        return text(
            """
            NOT EXISTS (
              SELECT 1
              FROM json_each(COALESCE(json_extract(obj.security, '$.compartments'), '[]'))
              WHERE value NOT IN :actor_compartments
            )
            """
        ).bindparams(bindparam("actor_compartments", actor_compartments, expanding=True))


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


def _discretionary_object_types(actor: Actor) -> set[str] | None:
    allowed: set[str] = set()
    for role in actor.roles:
        grants = ROLE_OBJECT_GRANTS.get(role, set())
        if "*" in grants:
            return None
        allowed.update(grants)
    return allowed


def _database_object_type_grants(actor: Actor) -> list[str]:
    granted_types = _discretionary_object_types(actor)
    if granted_types is None:
        return ["*"]
    return sorted(granted_types)


VisibilityDecisionCacheKey = tuple[str, tuple[str, ...], str, tuple[str, ...], str | None]
_VISIBILITY_DECISION_CACHE: dict[VisibilityDecisionCacheKey, ObjectVisibilityPredicate] = {}
_VISIBILITY_CACHE_HITS = 0
_VISIBILITY_CACHE_MISSES = 0


def _visibility_cache_key(actor: Actor, object_type: str | None) -> VisibilityDecisionCacheKey:
    return (
        actor.tenant_id,
        tuple(sorted(actor.roles)),
        actor.clearance,
        tuple(sorted(actor.compartments)),
        object_type,
    )


def reset_policy_decision_cache() -> None:
    global _VISIBILITY_CACHE_HITS, _VISIBILITY_CACHE_MISSES
    _VISIBILITY_DECISION_CACHE.clear()
    _VISIBILITY_CACHE_HITS = 0
    _VISIBILITY_CACHE_MISSES = 0


def policy_decision_cache_metrics() -> dict[str, int]:
    return {
        "hits": _VISIBILITY_CACHE_HITS,
        "misses": _VISIBILITY_CACHE_MISSES,
        "size": len(_VISIBILITY_DECISION_CACHE),
    }


def object_visibility_predicate(actor: Actor, object_type: str | None = None) -> ObjectVisibilityPredicate:
    global _VISIBILITY_CACHE_HITS, _VISIBILITY_CACHE_MISSES
    with tracer.start_as_current_span("policy.decide") as span:
        span.set_attribute("actor.id", actor.id)
        if object_type is not None:
            span.set_attribute("object.type", object_type)
        cache_key = _visibility_cache_key(actor, object_type)
        cached = _VISIBILITY_DECISION_CACHE.get(cache_key)
        if cached is not None:
            _VISIBILITY_CACHE_HITS += 1
            span.set_attribute("policy.cache_hit", True)
            span.set_attribute("policy.allowed", cached.allowed)
            return cached

        _VISIBILITY_CACHE_MISSES += 1
        span.set_attribute("policy.cache_hit", False)
        granted_types = _discretionary_object_types(actor)
        object_types: set[str] | None
        if granted_types is not None:
            object_types = {object_type} if object_type is not None else granted_types
            if object_type is not None and object_type not in granted_types:
                span.set_attribute("policy.allowed", False)
                predicate = ObjectVisibilityPredicate(
                    allowed=False,
                    tenant_key=actor.tenant_id,
                    max_classification_rank=_rank(actor.clearance),
                    compartments=set(actor.compartments),
                    object_types=object_types,
                )
                _VISIBILITY_DECISION_CACHE[cache_key] = predicate
                return predicate
        else:
            object_types = {object_type} if object_type is not None else None

        span.set_attribute("policy.allowed", True)
        predicate = ObjectVisibilityPredicate(
            allowed=True,
            tenant_key=actor.tenant_id,
            max_classification_rank=_rank(actor.clearance),
            compartments=set(actor.compartments),
            object_types=object_types,
        )
        _VISIBILITY_DECISION_CACHE[cache_key] = predicate
        return predicate


def opensearch_document_security_tokens(security: dict) -> dict[str, Any]:
    classification = str(security.get("classification", "internal"))
    raw_compartments = security.get("compartments", [])
    if not isinstance(raw_compartments, list):
        raise ValueError("security compartments must be a list")
    tokens = [f"classification:{classification}"]
    tokens.extend(f"compartment:{compartment}" for compartment in sorted({str(item) for item in raw_compartments}))
    return {"security_tokens": tokens, "security_token_count": len(tokens)}


def opensearch_token_filter(actor: Actor, object_type: str | None = None) -> dict[str, Any]:
    predicate = object_visibility_predicate(actor, object_type)
    if not predicate.allowed:
        return {"bool": {"must_not": [{"match_all": {}}]}}

    allowed_tokens = [
        f"classification:{level}"
        for level, rank in CLASSIFICATION_RANK.items()
        if rank <= predicate.max_classification_rank
    ]
    allowed_tokens.extend(f"compartment:{compartment}" for compartment in sorted(predicate.compartments))
    filters: list[dict[str, Any]] = [
        {"term": {"deleted": False}},
        {"term": {"tenant_key": predicate.tenant_key}},
        {
            "terms_set": {
                "security_tokens": {
                    "terms": allowed_tokens,
                    "minimum_should_match_field": "security_token_count",
                }
            }
        },
    ]
    if predicate.object_types is not None:
        filters.append({"terms": {"type": sorted(predicate.object_types)}})
    return {"bool": {"filter": filters}}


def tenant_installed_package_names(db: Session, actor: Actor) -> set[str]:
    from app.models import TenantPackageInstallModel

    return set(
        db.execute(
            select(TenantPackageInstallModel.package_name).where(
                TenantPackageInstallModel.tenant_key == actor.tenant_id
            )
        ).scalars()
    )


def tenant_can_use_package(db: Session, actor: Actor, package_name: str | None) -> bool:
    if package_name is None:
        return True
    return package_name in tenant_installed_package_names(db, actor)


def tenant_visible_object_types(db: Session, actor: Actor) -> set[str]:
    from app.models import ObjectTypeModel

    installed = tenant_installed_package_names(db, actor)
    rows = db.execute(select(ObjectTypeModel.key, ObjectTypeModel.package)).all()
    return {str(key) for key, package_name in rows if package_name is None or str(package_name) in installed}


def tenant_can_use_object_type(db: Session, actor: Actor, object_type: str) -> bool:
    return object_type in tenant_visible_object_types(db, actor)


def tenant_can_use_action_type(db: Session, actor: Actor, action: Any) -> bool:
    package_name = getattr(action, "package", None)
    return tenant_can_use_package(db, actor, str(package_name) if package_name is not None else None)


def can_see_object(actor: Actor, object_type: str, security: dict) -> bool:
    classification = security.get("classification", "internal")
    compartments = security.get("compartments", [])
    return _mandatory_ok(actor, classification, compartments) and _discretionary_object_ok(actor, object_type)


def can_read_classification(actor: Actor, classification: str) -> bool:
    return _rank(actor.clearance) >= _rank(classification)


def can_read_marking(actor: Actor, classification: str, compartments: list[str]) -> bool:
    return _mandatory_ok(actor, classification, compartments)


def install_database_policy_context(db: Session, actor: Actor) -> None:
    """Inject actor markings for PostgreSQL RLS policies."""
    if db.get_bind().dialect.name != "postgresql":
        return
    db.execute(text("SELECT set_config('app.tenant_key', :tenant_key, true)"), {"tenant_key": actor.tenant_id})
    db.execute(text("SELECT set_config('app.clearance', :clearance, true)"), {"clearance": str(_rank(actor.clearance))})
    db.execute(
        text("SELECT set_config('app.compartments', :compartments, true)"),
        {"compartments": json.dumps(sorted(actor.compartments))},
    )
    db.execute(
        text("SELECT set_config('app.object_types', :object_types, true)"),
        {"object_types": json.dumps(_database_object_type_grants(actor))},
    )


def redact_properties(
    actor: Actor,
    properties: dict,
    property_classifications: dict[str, str],
    property_markings: dict[str, dict[str, Any]] | None = None,
) -> tuple[dict, int]:
    """Drop properties whose classification exceeds the actor's clearance.

    Returns (visible_properties, redaction_count). We never leak the value of a
    hidden property; we simply omit it (and count it so pagination/UX can note it).
    """
    visible, redactions = {}, 0
    for name, value in properties.items():
        marking = (property_markings or {}).get(name)
        if marking is not None:
            level = str(marking.get("classification", property_classifications.get(name, "internal")))
            raw_compartments = marking.get("compartments", [])
            compartments = [str(item) for item in raw_compartments] if isinstance(raw_compartments, list) else []
            allowed = can_read_marking(actor, level, compartments)
        else:
            level = property_classifications.get(name, "internal")
            allowed = can_read_classification(actor, level)
        if allowed:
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


def can_read_audit_logs(actor: Actor) -> bool:
    return "admin" in actor.roles or "auditor" in actor.roles


def can_use_agent_function(actor: Actor, function_key: str) -> bool:
    for role in actor.roles:
        grants = ROLE_FUNCTION_GRANTS.get(role, set())
        if "*" in grants or function_key in grants:
            return True
    return False
