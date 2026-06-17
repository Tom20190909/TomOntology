from __future__ import annotations

from sqlalchemy import func, select

from app.core import edit_engine
from app.core import edits as E
from app.db import SessionLocal, init_db
from app.models import LinkModel, ObjectModel, OutboxModel, ProjectionCheckpointModel
from app.rules.worker import run_access_risk_rules_once
from app.seed.access_risk import seed

init_db()
with SessionLocal() as _db:
    seed(_db)


def test_rule_worker_materializes_findings_from_outbox_changes() -> None:
    rule_version = "access-risk.high-access.v1"
    with SessionLocal() as db:
        existing_wiki_link = (
            db.execute(
                select(LinkModel)
                .where(
                    LinkModel.from_rid == "ri.person.lina",
                    LinkModel.link_type == "accessedAsset",
                    LinkModel.to_rid == "ri.asset.wiki",
                )
                .limit(1)
            )
            .scalars()
            .first()
        )
        if existing_wiki_link is None:
            edit_engine.apply(
                db,
                [E.link("ri.person.lina", "accessedAsset", "ri.asset.wiki")],
                actor="bob",
                action_key="test.rule_worker.setup",
                idempotency_key=None,
            )
            db.flush()

        checkpoint_at = db.scalar(select(func.max(OutboxModel.id))) or 0
        checkpoint = db.get(ProjectionCheckpointModel, "rule_access_risk")
        if checkpoint is None:
            db.add(ProjectionCheckpointModel(name="rule_access_risk", last_outbox_id=checkpoint_at))
        else:
            checkpoint.last_outbox_id = checkpoint_at

        existing_crm_link = (
            db.execute(
                select(LinkModel)
                .where(
                    LinkModel.from_rid == "ri.person.lina",
                    LinkModel.link_type == "accessedAsset",
                    LinkModel.to_rid == "ri.asset.crm",
                )
                .limit(1)
            )
            .scalars()
            .first()
        )
        if existing_crm_link is None:
            trigger_edits = [E.link("ri.person.lina", "accessedAsset", "ri.asset.crm")]
        else:
            trigger_edits = [E.modify("ri.person.lina", "status", "active")]
        applied = edit_engine.apply(
            db,
            trigger_edits,
            actor="bob",
            action_key="test.rule_worker.trigger",
            idempotency_key=None,
        )
        assert applied
        db.flush()
        trigger_outbox = db.execute(select(OutboxModel).order_by(OutboxModel.id.desc()).limit(1)).scalars().one()
        result = run_access_risk_rules_once(db)
        checkpoint = db.get(ProjectionCheckpointModel, "rule_access_risk")
        finding = (
            db.execute(
                select(ObjectModel)
                .where(
                    ObjectModel.type == "RiskFinding",
                    ObjectModel.provenance["rule_version"].as_string() == rule_version,
                    ObjectModel.provenance["person_rid"].as_string() == "ri.person.lina",
                )
                .order_by(ObjectModel.rid.desc())
                .limit(1)
            )
            .scalars()
            .one_or_none()
        )
        db.commit()

    assert result.processed >= 1
    assert result.materialized >= 1
    assert result.last_outbox_id >= trigger_outbox.id
    assert checkpoint is not None
    assert checkpoint.last_outbox_id >= trigger_outbox.id
    assert finding is not None
    assert finding.properties["severity"] == "high"
    assert finding.provenance["kind"] == "rule_conclusion"
