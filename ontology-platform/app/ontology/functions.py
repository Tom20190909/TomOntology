"""Functions: derived properties and Action logic (V3 ch.3.3 / 6.7).

A derived property is a pure read function returning (value, classification).
An Action function is a pure function that READS state and RETURNS a list of
Edits — it never mutates the DB directly. The Edit Engine applies the result.
"""

from __future__ import annotations

from collections.abc import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import edits as E
from app.core.edits import Edit
from app.models import LinkModel, ObjectModel, SourceRegistryModel
from app.schemas import Actor, RawBatchCreate, SourceCreate


# ----------------------------------------------------------- derived properties
def _person_risk_score(db: Session, obj: ObjectModel) -> tuple[float, str]:
    """riskScore = function of how many assets the person can access.

    Reads Asset classifications => its security high-water mark is 'confidential'.
    """
    access_count = db.execute(
        select(LinkModel.id).where(LinkModel.from_rid == obj.rid, LinkModel.link_type == "accessedAsset")
    ).all()
    score = min(1.0, round(0.3 * len(access_count), 2))
    return score, "confidential"


DERIVED: dict[str, Callable[[Session, ObjectModel], tuple[object, str]]] = {
    "Person.riskScore": _person_risk_score,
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


ACTION_FUNCTIONS: dict[str, Callable[[Session, Actor, dict], list[Edit]]] = {
    "asset.revoke_access": _revoke_access,
    "risk.mark_false_positive": _mark_false_positive,
    "access.request_review": _request_review,
    "source.register": _register_source,
    "source.land_raw_batch": _land_raw_batch,
}
