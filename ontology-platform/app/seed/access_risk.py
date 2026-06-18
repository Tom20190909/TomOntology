"""Seed the MVP domain: Enterprise Access-Risk Governance (V3 ch.10).

Defines a small ontology (Person / Asset / RiskFinding), a few instances and
links, and three ActionTypes. Idempotent: safe to run on every startup.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    ActionTypeModel,
    AgentToolBindingModel,
    GraphLinkProjectionModel,
    LinkModel,
    LinkTypeModel,
    ObjectModel,
    ObjectTypeModel,
    OntologyPackageModel,
    OutboxModel,
    ProjectionCheckpointModel,
    PropertyTypeModel,
    TenantMembershipModel,
    TenantModel,
    TenantPackageInstallModel,
)

# (object_type, prop_key, data_type, classification, write_mode, derived_expr)
PROPERTIES: list[tuple[str, str, str, str, str, str | None]] = [
    ("Person", "name", "string", "internal", "pipeline-backed", None),
    ("Person", "email", "string", "internal", "pipeline-backed", None),
    ("Person", "status", "string", "internal", "pipeline-backed", None),
    ("Person", "department", "string", "internal", "pipeline-backed", None),
    ("Person", "salaryBand", "string", "confidential", "pipeline-backed", None),  # redaction demo
    ("Person", "riskScore", "float", "confidential", "derived", "Person.riskScore"),  # high-water demo
    ("Asset", "name", "string", "internal", "pipeline-backed", None),
    ("Asset", "system", "string", "internal", "pipeline-backed", None),
    ("Asset", "classification", "string", "internal", "pipeline-backed", None),
    ("Asset", "owner", "string", "internal", "pipeline-backed", None),
    ("RiskFinding", "severity", "string", "internal", "action-backed", None),
    ("RiskFinding", "status", "string", "internal", "action-backed", None),
    ("RiskFinding", "reason", "string", "internal", "action-backed", None),
]

OBJECT_TYPES: list[tuple[str, str, dict[str, object]]] = [
    ("Person", "Person", {"links": ["worksFor", "accessedAsset"], "actions": ["access.request_review"]}),
    ("Asset", "Asset", {"links": ["ownedBy"], "actions": ["asset.revoke_access"]}),
    ("RiskFinding", "Risk Finding", {"links": ["aboutPerson"], "actions": ["risk.mark_false_positive"]}),
]

LINK_TYPES: list[tuple[str, str, str, str]] = [
    ("accessedAsset", "Person", "Asset", "many"),
    ("aboutPerson", "RiskFinding", "Person", "one"),
]

ACTION_TYPES: list[tuple[str, str, str, dict[str, object]]] = [
    (
        "asset.revoke_access",
        "Revoke Asset Access",
        "Asset",
        {
            "input": {"person_rid": "Person", "asset_rid": "Asset", "reason": "string"},
            "approval_when_classification_in": ["confidential", "secret"],
        },
    ),
    (
        "risk.mark_false_positive",
        "Mark Finding False Positive",
        "RiskFinding",
        {"input": {"finding_rid": "RiskFinding"}},
    ),
    (
        "access.request_review",
        "Request Access Review",
        "Person",
        {"input": {"person_rid": "Person", "reason": "string"}},
    ),
    (
        "rule.evaluate_access_risk",
        "Evaluate Access Risk Rule",
        "RiskFinding",
        {
            "input": {"person_rid": "Person", "rule_version": "string"},
            "function_key": "rule.access_risk.high_access",
            "function_version": "v1",
            "platform_action": True,
        },
    ),
    (
        "source.register",
        "Register Source",
        "Asset",
        {
            "input": {
                "key": "string",
                "kind": "csv|jdbc|rest",
                "display_name": "string",
                "config": "json",
                "classification": "public|internal|confidential|secret",
            },
            "platform_action": True,
        },
    ),
    (
        "source.land_raw_batch",
        "Land Raw Batch",
        "Asset",
        {
            "input": {
                "source_key": "string",
                "batch_key": "string",
                "source_version": "int",
                "rows": "json[]",
                "provenance": "json",
                "status": "landed|quarantined|rejected",
            },
            "platform_action": True,
        },
    ),
    (
        "mapping.evaluate_quality",
        "Evaluate Raw Quality Rules",
        "Asset",
        {
            "input": {
                "batch_key": "string",
                "rule_version": "string",
                "rules": "json[]",
            },
            "platform_action": True,
        },
    ),
    (
        "mapping.materialize",
        "Materialize Clean Raw Rows",
        "Asset",
        {
            "input": {
                "batch_key": "string",
                "rule_version": "string",
                "mapping": "json",
            },
            "platform_action": True,
        },
    ),
    (
        "identity.merge_identity",
        "Merge Identity",
        "Person",
        {
            "input": {
                "candidate_id": "int",
                "survivor_rid": "Person",
                "superseded_rid": "Person",
                "reason": "string",
            },
            "platform_action": True,
        },
    ),
]

AGENT_TOOL_BINDINGS: list[tuple[str, str, str, str, str, str]] = [
    (
        "tool.action.access_request_review",
        "access.request_review",
        "Request Access Review",
        "Draft or submit an access review request for a visible Person.",
        "T1",
        "medium",
    ),
    (
        "tool.action.risk_mark_false_positive",
        "risk.mark_false_positive",
        "Mark Finding False Positive",
        "Draft or submit a false-positive disposition for a visible RiskFinding.",
        "T1",
        "medium",
    ),
    (
        "tool.action.asset_revoke_access",
        "asset.revoke_access",
        "Revoke Asset Access",
        "Draft a revocation of a person's access to a visible Asset. Approval may be required.",
        "T1",
        "high",
    ),
]

DEFAULT_TENANT_MEMBERS: dict[str, list[str]] = {
    "alice": ["security-analyst"],
    "bob": ["security-admin", "admin"],
    "carol": ["auditor"],
    "dave": ["admin"],
}


def seed(db: Session) -> None:
    if db.get(TenantModel, "default") is None:
        db.add(TenantModel(key="default", display_name="Default Tenant"))
    if db.get(OntologyPackageModel, "enterprise_access_risk") is None:
        db.add(
            OntologyPackageModel(
                name="enterprise_access_risk",
                version="1.0.0",
                owner="platform",
                status="published",
                branch="main",
            )
        )
    db.flush()
    default_install = db.execute(
        select(TenantPackageInstallModel.id).where(
            TenantPackageInstallModel.tenant_key == "default",
            TenantPackageInstallModel.package_name == "enterprise_access_risk",
        )
    ).first()
    if default_install is None:
        db.add(
            TenantPackageInstallModel(
                tenant_key="default",
                package_name="enterprise_access_risk",
                package_version="1.0.0",
                installed_by="seed",
            )
        )
        db.flush()
    for actor_id, roles in DEFAULT_TENANT_MEMBERS.items():
        if db.get(TenantMembershipModel, {"tenant_key": "default", "actor_id": actor_id}) is None:
            db.add(TenantMembershipModel(tenant_key="default", actor_id=actor_id, roles=roles))
    db.flush()

    for key, name, defn in OBJECT_TYPES:
        if db.get(ObjectTypeModel, key) is None:
            db.add(ObjectTypeModel(key=key, package="enterprise_access_risk", display_name=name, definition=defn))
    for ot, k, dt, cls, wm, expr in PROPERTIES:
        exists = db.execute(
            select(PropertyTypeModel.id).where(PropertyTypeModel.object_type_key == ot, PropertyTypeModel.key == k)
        ).first()
        if exists is None:
            db.add(
                PropertyTypeModel(
                    object_type_key=ot, key=k, data_type=dt, classification=cls, write_mode=wm, derived_expr=expr
                )
            )
    for k, ft, tt, card in LINK_TYPES:
        if db.get(LinkTypeModel, k) is None:
            db.add(LinkTypeModel(key=k, from_type=ft, to_type=tt, cardinality=card))
    for k, name, tt, action_defn in ACTION_TYPES:
        if db.get(ActionTypeModel, k) is None:
            db.add(
                ActionTypeModel(
                    key=k,
                    package="enterprise_access_risk",
                    display_name=name,
                    target_type=tt,
                    definition=action_defn,
                )
            )

    db.flush()

    for key, action_key, display_name, description, autonomy_tier, risk_tier in AGENT_TOOL_BINDINGS:
        if db.get(AgentToolBindingModel, key) is None:
            action = db.get(ActionTypeModel, action_key)
            if action is not None:
                db.add(
                    AgentToolBindingModel(
                        key=key,
                        binding_type="action",
                        bound_to=action_key,
                        display_name=display_name,
                        description_for_llm=description,
                        input_schema=action.definition.get("input", {}),
                        autonomy_tier=autonomy_tier,
                        risk_tier=risk_tier,
                        enabled=True,
                    )
                )

    if db.execute(select(ObjectModel.rid)).first():
        _ensure_seed_graph_projection(db)
        db.commit()
        return  # instances already seeded

    # ---- instances ----
    p1 = ObjectModel(
        rid="ri.person.zhangwei",
        type="Person",
        primary_key={"employee_id": "E10086"},
        properties={
            "name": "Zhang Wei",
            "email": "zhang.wei@example.com",
            "status": "active",
            "department": "sales",
            "salaryBand": "B4",
        },
        security={"classification": "internal"},
    )
    p2 = ObjectModel(
        rid="ri.person.lina",
        type="Person",
        primary_key={"employee_id": "E10090"},
        properties={
            "name": "Li Na",
            "email": "li.na@example.com",
            "status": "active",
            "department": "it",
            "salaryBand": "B5",
        },
        security={"classification": "internal"},
    )
    a1 = ObjectModel(
        rid="ri.asset.crm",
        type="Asset",
        primary_key={"system": "crm-prod"},
        properties={"name": "CRM Prod", "system": "crm", "classification": "confidential", "owner": "sales"},
        security={"classification": "confidential"},
    )
    a2 = ObjectModel(
        rid="ri.asset.wiki",
        type="Asset",
        primary_key={"system": "wiki"},
        properties={"name": "Internal Wiki", "system": "wiki", "classification": "internal", "owner": "it"},
        security={"classification": "internal"},
    )
    a3 = ObjectModel(
        rid="ri.asset.vault",
        type="Asset",
        primary_key={"system": "secret-vault"},
        properties={"name": "Secret Vault", "system": "vault", "classification": "secret", "owner": "security"},
        security={"classification": "secret", "compartments": ["project-x"]},
    )
    rf1 = ObjectModel(
        rid="ri.riskfinding.rf1",
        type="RiskFinding",
        primary_key={"about": "ri.person.zhangwei"},
        properties={"severity": "high", "status": "open", "reason": "access to confidential asset from new device"},
        security={"classification": "internal"},
    )
    db.add_all([p1, p2, a1, a2, a3, rf1])
    db.add_all(
        [
            LinkModel(from_rid="ri.person.zhangwei", link_type="accessedAsset", to_rid="ri.asset.crm"),
            LinkModel(from_rid="ri.person.zhangwei", link_type="accessedAsset", to_rid="ri.asset.vault"),
            LinkModel(from_rid="ri.person.lina", link_type="accessedAsset", to_rid="ri.asset.wiki"),
            LinkModel(from_rid="ri.riskfinding.rf1", link_type="aboutPerson", to_rid="ri.person.zhangwei"),
        ]
    )
    db.flush()
    _ensure_seed_graph_projection(db)
    db.commit()


def _ensure_seed_graph_projection(db: Session) -> None:
    links = db.execute(select(LinkModel).order_by(LinkModel.id)).scalars().all()
    if not links:
        return
    outbox = (
        db.execute(
            select(OutboxModel)
            .where(OutboxModel.topic == "seed.graph_projection")
            .order_by(OutboxModel.id.desc())
            .limit(1)
        )
        .scalars()
        .one_or_none()
    )
    if outbox is None:
        outbox = OutboxModel(topic="seed.graph_projection", payload={"source": "seed.access_risk"})
        db.add(outbox)
        db.flush()
    for link in links:
        from_obj = db.get(ObjectModel, link.from_rid)
        to_obj = db.get(ObjectModel, link.to_rid)
        if from_obj is None or to_obj is None or from_obj.tenant_key != to_obj.tenant_key:
            continue
        existing = (
            db.execute(
                select(GraphLinkProjectionModel).where(
                    GraphLinkProjectionModel.from_rid == link.from_rid,
                    GraphLinkProjectionModel.link_type == link.link_type,
                    GraphLinkProjectionModel.to_rid == link.to_rid,
                )
            )
            .scalars()
            .one_or_none()
        )
        if existing is None:
            db.add(
                GraphLinkProjectionModel(
                    tenant_key=from_obj.tenant_key,
                    from_rid=link.from_rid,
                    link_type=link.link_type,
                    to_rid=link.to_rid,
                    deleted=False,
                    projected_outbox_id=outbox.id,
                )
            )
        else:
            existing.tenant_key = from_obj.tenant_key
            existing.deleted = False
            existing.projected_outbox_id = outbox.id
    checkpoint = db.get(ProjectionCheckpointModel, "graph_links")
    if checkpoint is None:
        db.add(ProjectionCheckpointModel(name="graph_links", last_outbox_id=outbox.id, lag_seconds=0.0))
    else:
        checkpoint.last_outbox_id = max(checkpoint.last_outbox_id, outbox.id)
        checkpoint.lag_seconds = 0.0
