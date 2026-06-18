"""Functions: derived properties and Action logic (V3 ch.3.3 / 6.7).

A derived property is a pure read function returning (value, classification).
An Action function is a pure function that READS state and RETURNS a list of
Edits — it never mutates the DB directly. The Edit Engine applies the result.
"""

from __future__ import annotations

import datetime as dt
import hashlib
from collections.abc import Callable
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import edits as E
from app.core import policy
from app.core.edits import Edit
from app.ingest.quality import evaluate_quality_rules
from app.mapping.materialize import materialize_clean_rows
from app.models import (
    EntityResolutionCandidateModel,
    GraphLinkProjectionModel,
    ObjectModel,
    RawBatchModel,
    RawQualityDecisionModel,
    RawRowModel,
    SourceRegistryModel,
)
from app.schemas import Actor, RawBatchCreate, SourceCreate

# ----------------------------------------------------------- derived properties
RISK_SCORE_RULE_VERSION = "Person.riskScore.v1"
HIGH_ACCESS_RULE_KEY = "access-risk.high-access"
HIGH_ACCESS_THRESHOLD = 0.5


def _risk_score_evaluation(db: Session, obj: ObjectModel) -> dict[str, Any]:
    rows = (
        db.execute(
            select(GraphLinkProjectionModel.to_rid, ObjectModel.type, ObjectModel.security)
            .join(ObjectModel, ObjectModel.rid == GraphLinkProjectionModel.to_rid)
            .where(
                GraphLinkProjectionModel.tenant_key == obj.tenant_key,
                GraphLinkProjectionModel.from_rid == obj.rid,
                GraphLinkProjectionModel.link_type == "accessedAsset",
                GraphLinkProjectionModel.deleted.is_(False),
                ObjectModel.deleted.is_(False),
            )
            .order_by(GraphLinkProjectionModel.to_rid)
        )
        .mappings()
        .all()
    )
    dependency_facts: list[dict[str, Any]] = []
    levels = ["confidential"]
    compartments: set[str] = set()
    for row in rows:
        security = row["security"] or {}
        classification = str(security.get("classification", "internal"))
        raw_compartments = security.get("compartments", [])
        fact_compartments = [str(item) for item in raw_compartments] if isinstance(raw_compartments, list) else []
        levels.append(classification)
        compartments.update(fact_compartments)
        dependency_facts.append(
            {
                "type": "link",
                "from_rid": obj.rid,
                "link_type": "accessedAsset",
                "to_rid": row["to_rid"],
                "target_type": row["type"],
                "classification": classification,
                "compartments": fact_compartments,
            }
        )
    return {
        "value": min(1.0, round(0.3 * len(rows), 2)),
        "classification": policy.high_water_mark(levels),
        "compartments": sorted(compartments),
        "function": "Person.riskScore",
        "rule_version": RISK_SCORE_RULE_VERSION,
        "evaluated_at": dt.datetime.now(dt.UTC),
        "dependency_facts": dependency_facts,
    }


def _person_risk_score(db: Session, obj: ObjectModel) -> tuple[float, str]:
    """riskScore = function of how many assets the person can access.

    Reads Asset markings => its security marking is the high-water mark of dependencies.
    """
    evaluation = _risk_score_evaluation(db, obj)
    return float(evaluation["value"]), str(evaluation["classification"])


DERIVED: dict[str, Callable[[Session, ObjectModel], tuple[object, str]]] = {
    "Person.riskScore": _person_risk_score,
}

DERIVED_EXPLAINERS: dict[str, Callable[[Session, ObjectModel], dict[str, Any]]] = {
    "Person.riskScore": _risk_score_evaluation,
}


# ----------------------------------------------------------------- action logic
def _revoke_access(db: Session, actor: Actor, inp: dict) -> list[Edit]:
    person_rid, asset_rid = inp["person_rid"], inp["asset_rid"]
    return [E.unlink(person_rid, "accessedAsset", asset_rid)]


def _mark_false_positive(db: Session, actor: Actor, inp: dict) -> list[Edit]:
    return [E.modify(inp["finding_rid"], "status", "false_positive")]


def _request_review(db: Session, actor: Actor, inp: dict) -> list[Edit]:
    finding = E.create(
        "RiskFinding",
        primary_key={"about": inp["person_rid"]},
        properties={"severity": "medium", "status": "open", "reason": inp.get("reason", "manual review")},
        security={"classification": "internal"},
    )
    assert finding.rid is not None
    return [finding, E.link(finding.rid, "aboutPerson", inp["person_rid"])]


def _evaluate_access_risk(db: Session, actor: Actor, inp: dict) -> list[Edit]:
    person_rid = inp.get("person_rid")
    rule_version = inp.get("rule_version", "access-risk.high-access.v1")
    if not isinstance(person_rid, str):
        raise ValueError("person_rid is required")
    if not isinstance(rule_version, str) or not rule_version:
        raise ValueError("rule_version is required")
    person = db.get(ObjectModel, person_rid)
    if person is None or person.deleted or person.type != "Person":
        raise ValueError("person not found")

    evaluation = _risk_score_evaluation(db, person)
    risk_score = float(evaluation["value"])
    if risk_score < HIGH_ACCESS_THRESHOLD:
        return []

    finding_rid = _rule_finding_rid(person_rid, rule_version)
    if db.get(ObjectModel, finding_rid) is not None:
        return []
    raw_compartments = evaluation.get("compartments", [])
    compartments = [str(item) for item in raw_compartments] if isinstance(raw_compartments, list) else []
    security: dict[str, Any] = {"classification": str(evaluation["classification"])}
    if compartments:
        security["compartments"] = compartments
    provenance = {
        "kind": "rule_conclusion",
        "rule_key": HIGH_ACCESS_RULE_KEY,
        "rule_version": rule_version,
        "person_rid": person_rid,
        "derived_property": "Person.riskScore",
        "derived_rule_version": evaluation["rule_version"],
        "risk_score": risk_score,
        "threshold": HIGH_ACCESS_THRESHOLD,
        "evaluated_at": dt.datetime.now(dt.UTC).isoformat(),
        "dependency_facts": evaluation["dependency_facts"],
    }
    finding = E.create(
        "RiskFinding",
        rid=finding_rid,
        primary_key={"rule": HIGH_ACCESS_RULE_KEY, "person_rid": person_rid},
        properties={
            "severity": "high",
            "status": "open",
            "reason": f"riskScore {risk_score:.2f} met {HIGH_ACCESS_RULE_KEY} threshold",
        },
        security=security,
        provenance=provenance,
    )
    return [finding, E.link(finding_rid, "aboutPerson", person_rid)]


def _rule_finding_rid(person_rid: str, rule_version: str) -> str:
    digest = hashlib.sha256(f"{HIGH_ACCESS_RULE_KEY}:{rule_version}:{person_rid}".encode()).hexdigest()[:16]
    return f"ri.riskfinding.rule.{digest}"


def _register_source(db: Session, actor: Actor, inp: dict) -> list[Edit]:
    source = SourceCreate.model_validate(inp)
    return [
        E.register_source(
            key=source.key,
            kind=source.kind,
            display_name=source.display_name,
            config=source.config,
            classification=source.classification,
        )
    ]


def _land_raw_batch(db: Session, actor: Actor, inp: dict) -> list[Edit]:
    source_key = inp.get("source_key")
    if not isinstance(source_key, str):
        raise ValueError("source_key is required")
    if db.get(SourceRegistryModel, source_key) is None:
        raise ValueError(f"source not found: {source_key}")
    batch = RawBatchCreate.model_validate(inp)
    return [
        E.land_raw_batch(
            source_key=source_key,
            batch_key=batch.batch_key,
            source_version=batch.source_version,
            rows=batch.rows,
            provenance=batch.provenance,
            status=batch.status,
        )
    ]


def _canonical_failed_rules(failed_rules: object) -> list[dict[str, Any]]:
    if not isinstance(failed_rules, list):
        return []
    rules = [rule for rule in failed_rules if isinstance(rule, dict)]
    return sorted(rules, key=lambda rule: (str(rule.get("field")), str(rule.get("rule")), str(rule.get("on_fail"))))


def _canonical_quality_decision(decision: dict[str, Any]) -> dict[str, Any]:
    return {
        "row_id": decision.get("row_id"),
        "row_ordinal": decision.get("row_ordinal"),
        "status": decision.get("status"),
        "failed_rules": _canonical_failed_rules(decision.get("failed_rules")),
    }


def _persisted_quality_decision(decision: RawQualityDecisionModel) -> dict[str, Any]:
    return {
        "row_id": decision.row_id,
        "row_ordinal": decision.row_ordinal,
        "status": decision.status,
        "failed_rules": decision.failed_rules,
    }


def _evaluate_quality(db: Session, actor: Actor, inp: dict) -> list[Edit]:
    batch_key = inp.get("batch_key")
    rule_version = inp.get("rule_version")
    rules = inp.get("rules")
    if not isinstance(batch_key, str):
        raise ValueError("batch_key is required")
    if not isinstance(rule_version, str) or not rule_version:
        raise ValueError("rule_version is required")
    if not isinstance(rules, list) or not all(isinstance(rule, dict) for rule in rules):
        raise ValueError("rules must be a list of objects")

    batch = db.get(RawBatchModel, batch_key)
    if batch is None:
        raise ValueError(f"raw batch not found: {batch_key}")
    rows = (
        db.execute(select(RawRowModel).where(RawRowModel.batch_key == batch_key).order_by(RawRowModel.ordinal))
        .scalars()
        .all()
    )
    decisions = evaluate_quality_rules(rows, rules)
    existing = (
        db.execute(
            select(RawQualityDecisionModel)
            .where(
                RawQualityDecisionModel.batch_key == batch_key,
                RawQualityDecisionModel.rule_version == rule_version,
            )
            .order_by(RawQualityDecisionModel.row_ordinal)
        )
        .scalars()
        .all()
    )
    if existing:
        persisted = [_canonical_quality_decision(_persisted_quality_decision(decision)) for decision in existing]
        proposed = [_canonical_quality_decision(decision) for decision in decisions]
        if persisted != proposed:
            raise ValueError(f"quality decisions already exist for {batch_key} at {rule_version}")
        return []
    return [
        E.record_quality_decisions(
            source_key=batch.source_key,
            batch_key=batch.key,
            rule_version=rule_version,
            decisions=decisions,
        )
    ]


def _materialize_mapping(db: Session, actor: Actor, inp: dict) -> list[Edit]:
    batch_key = inp.get("batch_key")
    rule_version = inp.get("rule_version")
    mapping = inp.get("mapping")
    if not isinstance(batch_key, str):
        raise ValueError("batch_key is required")
    if not isinstance(rule_version, str) or not rule_version:
        raise ValueError("rule_version is required")
    if not isinstance(mapping, dict):
        raise ValueError("mapping must be an object")
    return materialize_clean_rows(db, batch_key, rule_version, mapping, tenant_key=actor.tenant_id)


def _merge_identity(db: Session, actor: Actor, inp: dict) -> list[Edit]:
    candidate_id = inp.get("candidate_id")
    survivor_rid = inp.get("survivor_rid")
    superseded_rid = inp.get("superseded_rid")
    reason = inp.get("reason", "identity merge")
    if not isinstance(candidate_id, int):
        raise ValueError("candidate_id is required")
    if not isinstance(survivor_rid, str) or not isinstance(superseded_rid, str):
        raise ValueError("survivor_rid and superseded_rid are required")
    if survivor_rid == superseded_rid:
        raise ValueError("survivor and superseded objects must differ")
    if not isinstance(reason, str) or not reason:
        raise ValueError("reason is required")

    candidate = db.get(EntityResolutionCandidateModel, candidate_id)
    if candidate is None:
        raise ValueError("entity resolution candidate not found")
    if candidate.left_rid != survivor_rid or candidate.right_rid != superseded_rid:
        raise ValueError("merge direction must match the candidate pair")

    survivor = db.get(ObjectModel, survivor_rid)
    superseded = db.get(ObjectModel, superseded_rid)
    if survivor is None or superseded is None or survivor.deleted:
        raise ValueError("merge objects must exist")
    if survivor.type != superseded.type or survivor.type != candidate.object_type:
        raise ValueError("merge objects must have the candidate object type")
    if superseded.deleted and superseded.properties.get("mergedInto") == survivor_rid:
        return []
    if candidate.status != "pending":
        raise ValueError("pending entity resolution candidate not found")
    if superseded.deleted:
        raise ValueError("superseded object is already deleted")

    return [
        E.modify(superseded_rid, "mergedInto", survivor_rid),
        E.modify(superseded_rid, "mergeReason", reason),
        E.resolve_er_candidate(
            candidate_id,
            "accepted",
            {
                "left_rid": candidate.left_rid,
                "right_rid": candidate.right_rid,
                "object_type": candidate.object_type,
                "match_kind": candidate.match_kind,
                "relation": candidate.relation,
                "confidence": candidate.confidence,
                "score_band": candidate.score_band,
                "match_version": candidate.match_version,
            },
        ),
        E.delete(superseded_rid),
    ]


ACTION_FUNCTIONS: dict[str, Callable[[Session, Actor, dict], list[Edit]]] = {
    "asset.revoke_access": _revoke_access,
    "risk.mark_false_positive": _mark_false_positive,
    "access.request_review": _request_review,
    "rule.evaluate_access_risk": _evaluate_access_risk,
    "source.register": _register_source,
    "source.land_raw_batch": _land_raw_batch,
    "mapping.evaluate_quality": _evaluate_quality,
    "mapping.materialize": _materialize_mapping,
    "identity.merge_identity": _merge_identity,
}
