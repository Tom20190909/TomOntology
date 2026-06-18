from __future__ import annotations

import json
import re
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

from app.db import _sqlite_fast_path_column_statements

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _alembic_config(database_url: str) -> Config:
    cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(PROJECT_ROOT / "migrations"))
    cfg.set_main_option("sqlalchemy.url", database_url)
    return cfg


def test_initial_migration_upgrades_and_downgrades_on_sqlite(tmp_path: Path) -> None:
    database_url = f"sqlite:///{tmp_path / 'migration.db'}"
    cfg = _alembic_config(database_url)

    command.upgrade(cfg, "head")

    engine = create_engine(database_url)
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    assert {
        "ontology_package",
        "tenant",
        "tenant_package_install",
        "tenant_membership",
        "ontology_branch",
        "ontology_schema_change",
        "deployment_site",
        "deployment_health_evidence",
        "deployment_recovery_plan",
        "deployment_recovery_run",
        "compliance_evidence_bundle",
        "object_type",
        "property_type",
        "link_type",
        "action_type",
        "policy_binding",
        "obj",
        "obj_link",
        "edit_log",
        "audit_log",
        "outbox",
        "source_registry",
        "mapping_spec",
        "raw_batch",
        "raw_row",
        "raw_quality_decision",
        "entity_resolution_candidate",
        "projection_checkpoint",
        "object_search_projection",
        "graph_link_projection",
        "approval_request",
        "iam_access_grant",
        "writeback_attempt",
        "objectset_subscription",
        "workbench_objectset",
        "workbench_comment",
        "alert_event",
        "agent_tool_binding",
        "agent_autonomy_eval_gate",
        "agent_eval_report",
        "ontology_vector_projection",
    } <= tables

    obj_columns = {column["name"] for column in inspector.get_columns("obj")}
    assert {"tenant_key", "valid_time", "system_time"} <= obj_columns

    audit_columns = {column["name"] for column in inspector.get_columns("audit_log")}
    assert {"prev_hash", "row_hash"} <= audit_columns

    approval_columns = {column["name"] for column in inspector.get_columns("approval_request")}
    assert "idempotency_key" in approval_columns
    ontology_branch_columns = {column["name"] for column in inspector.get_columns("ontology_branch")}
    assert "base_schema_versions" in ontology_branch_columns
    deployment_site_columns = {column["name"] for column in inspector.get_columns("deployment_site")}
    assert {"tenant_key", "site_key", "region", "role", "rpo_seconds", "rto_seconds"} <= deployment_site_columns
    health_evidence_columns = {column["name"] for column in inspector.get_columns("deployment_health_evidence")}
    assert {"site_id", "rpo_met", "rto_met", "audit_id", "evidence_hash"} <= health_evidence_columns
    recovery_plan_columns = {column["name"] for column in inspector.get_columns("deployment_recovery_plan")}
    assert {"primary_site_id", "recovery_site_id", "rpo_seconds", "rto_seconds"} <= recovery_plan_columns
    recovery_run_columns = {column["name"] for column in inspector.get_columns("deployment_recovery_run")}
    assert {
        "backup_lag_seconds",
        "restore_duration_seconds",
        "rpo_met",
        "rto_met",
        "audit_id",
        "evidence_hash",
    } <= recovery_run_columns
    compliance_bundle_columns = {column["name"] for column in inspector.get_columns("compliance_evidence_bundle")}
    assert {"tenant_key", "bundle_key", "scope", "status", "controls", "audit_id", "evidence_hash"} <= (
        compliance_bundle_columns
    )
    deployment_site_constraints = {
        constraint["name"] for constraint in inspector.get_unique_constraints("deployment_site")
    }
    assert "uq_deployment_site_id_tenant" in deployment_site_constraints
    recovery_plan_constraints = {
        constraint["name"] for constraint in inspector.get_unique_constraints("deployment_recovery_plan")
    }
    assert "uq_deployment_recovery_plan_id_tenant" in recovery_plan_constraints
    health_fks = inspector.get_foreign_keys("deployment_health_evidence")
    assert any(
        fk["name"] == "fk_deployment_health_site_tenant"
        and fk["constrained_columns"] == ["site_id", "tenant_key"]
        and fk["referred_table"] == "deployment_site"
        and fk["referred_columns"] == ["id", "tenant_key"]
        for fk in health_fks
    )
    recovery_plan_fks = inspector.get_foreign_keys("deployment_recovery_plan")
    assert any(fk["name"] == "fk_recovery_plan_primary_site_tenant" for fk in recovery_plan_fks)
    assert any(fk["name"] == "fk_recovery_plan_recovery_site_tenant" for fk in recovery_plan_fks)
    recovery_run_fks = inspector.get_foreign_keys("deployment_recovery_run")
    assert any(
        fk["name"] == "fk_recovery_run_plan_tenant"
        and fk["constrained_columns"] == ["plan_id", "tenant_key"]
        and fk["referred_table"] == "deployment_recovery_plan"
        and fk["referred_columns"] == ["id", "tenant_key"]
        for fk in recovery_run_fks
    )

    object_projection_columns = {column["name"] for column in inspector.get_columns("object_search_projection")}
    assert "tenant_key" in object_projection_columns
    assert "property_classifications" in object_projection_columns
    assert "security_tokens" in object_projection_columns
    assert "security_token_count" in object_projection_columns
    vector_projection_columns = {column["name"] for column in inspector.get_columns("ontology_vector_projection")}
    assert "tenant_key" in vector_projection_columns
    graph_projection_columns = {column["name"] for column in inspector.get_columns("graph_link_projection")}
    assert "tenant_key" in graph_projection_columns
    graph_indexes = {index["name"] for index in inspector.get_indexes("graph_link_projection")}
    assert "ix_graph_link_projection_tenant_from_type_deleted" in graph_indexes
    assert "ix_graph_link_projection_tenant_to_type_deleted" in graph_indexes
    assert "ix_graph_link_projection_tenant_from_deleted" in graph_indexes
    assert "ix_graph_link_projection_tenant_to_deleted" in graph_indexes
    er_candidate_columns = {column["name"] for column in inspector.get_columns("entity_resolution_candidate")}
    assert {"relation", "features", "evidence", "score_band"} <= er_candidate_columns

    edit_indexes = inspector.get_indexes("edit_log")
    assert any(index["unique"] and "idempotency" in index["name"] for index in edit_indexes)
    approval_indexes = inspector.get_indexes("approval_request")
    assert any(index["unique"] and "pending_idempotency" in index["name"] for index in approval_indexes)
    autonomy_gate_columns = {column["name"] for column in inspector.get_columns("agent_autonomy_eval_gate")}
    assert {
        "tenant_key",
        "autonomy_tier",
        "scope",
        "status",
        "thresholds",
        "metrics",
        "evidence_hash",
        "expires_at",
        "audit_id",
    } <= autonomy_gate_columns
    autonomy_gate_indexes = {index["name"] for index in inspector.get_indexes("agent_autonomy_eval_gate")}
    assert "ix_agent_autonomy_eval_gate_lookup" in autonomy_gate_indexes
    eval_report_columns = {column["name"] for column in inspector.get_columns("agent_eval_report")}
    assert {
        "tenant_key",
        "status",
        "summary",
        "cases",
        "metrics",
        "report_hash",
        "evidence_hash",
        "recorded_by",
        "audit_id",
        "expires_at",
    } <= eval_report_columns
    eval_report_indexes = {index["name"] for index in inspector.get_indexes("agent_eval_report")}
    assert "ix_agent_eval_report_lookup" in eval_report_indexes
    branch_change_constraints = inspector.get_unique_constraints("ontology_schema_change")
    assert any(
        constraint["name"] == "uq_ontology_schema_change_unique_status" for constraint in branch_change_constraints
    )

    command.downgrade(cfg, "base")
    inspector = inspect(engine)
    assert "obj" not in inspector.get_table_names()


def test_sqlite_er_candidate_fast_path_adds_metadata_constraints() -> None:
    statements = _sqlite_fast_path_column_statements(set())

    relation_statement = next(statement for statement in statements if "ADD COLUMN relation" in statement)
    score_band_statement = next(statement for statement in statements if "ADD COLUMN score_band" in statement)
    assert "CHECK (relation IN ('same_as', 'possibly_same_as', 'conflicts_with', 'supersedes'))" in relation_statement
    assert "CHECK (score_band IN ('auto', 'review', 'reject'))" in score_band_statement


def test_audit_hash_migration_backfills_existing_rows(tmp_path: Path) -> None:
    database_url = f"sqlite:///{tmp_path / 'audit_backfill.db'}"
    cfg = _alembic_config(database_url)
    engine = create_engine(database_url)

    command.upgrade(cfg, "0001_initial")
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO audit_log
                  (actor, action_key, purpose, decision, edits, simulation, status)
                VALUES
                  ('bob', 'risk.mark_false_positive', 'security_investigation',
                   '{"allowed": true}', '[]', '{}', 'applied')
                """
            )
        )

    command.upgrade(cfg, "head")

    from sqlalchemy.orm import Session

    from app.core.audit import verify_audit_chain

    with Session(engine) as db:
        assert verify_audit_chain(db) is True


def test_graph_projection_migration_backfills_existing_links(tmp_path: Path) -> None:
    database_url = f"sqlite:///{tmp_path / 'graph_backfill.db'}"
    cfg = _alembic_config(database_url)
    engine = create_engine(database_url)

    command.upgrade(cfg, "0007_projection_worker")
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO object_type (key, display_name, definition) VALUES ('Person', 'Person', '{}')"))
        conn.execute(text("INSERT INTO object_type (key, display_name, definition) VALUES ('Asset', 'Asset', '{}')"))
        conn.execute(
            text(
                """
                INSERT INTO link_type (key, from_type, to_type)
                VALUES ('accessedAsset', 'Person', 'Asset')
                """
            )
        )
        conn.execute(
            text(
                """
                INSERT INTO obj (rid, type, primary_key, properties, security, provenance)
                VALUES
                  ('ri.person.backfill', 'Person', '{}', '{}', '{"classification":"internal"}', '{}'),
                  ('ri.asset.backfill', 'Asset', '{}', '{}', '{"classification":"internal"}', '{}')
                """
            )
        )
        conn.execute(
            text(
                """
                INSERT INTO obj_link (from_rid, link_type, to_rid)
                VALUES ('ri.person.backfill', 'accessedAsset', 'ri.asset.backfill')
                """
            )
        )

    command.upgrade(cfg, "head")

    with engine.connect() as conn:
        row = conn.execute(text("SELECT * FROM graph_link_projection")).mappings().one()
        outbox_topic = conn.execute(
            text("SELECT topic FROM outbox WHERE id = :id"), {"id": row["projected_outbox_id"]}
        ).scalar_one()

    assert row["from_rid"] == "ri.person.backfill"
    assert row["link_type"] == "accessedAsset"
    assert row["to_rid"] == "ri.asset.backfill"
    assert row["deleted"] in (False, 0)
    assert outbox_topic == "projection.graph.backfill"


def test_projection_property_classification_migration_backfills_existing_rows(tmp_path: Path) -> None:
    database_url = f"sqlite:///{tmp_path / 'projection_classifications.db'}"
    cfg = _alembic_config(database_url)
    engine = create_engine(database_url)

    command.upgrade(cfg, "0009_mapping_spec_registry")
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO object_type (key, display_name, definition) VALUES ('Person', 'Person', '{}')"))
        conn.execute(
            text(
                """
                INSERT INTO property_type (object_type, key, data_type, classification, write_mode)
                VALUES
                  ('Person', 'status', 'string', 'internal', 'pipeline-backed'),
                  ('Person', 'salaryBand', 'string', 'confidential', 'pipeline-backed')
                """
            )
        )
        conn.execute(
            text(
                """
                INSERT INTO obj (rid, type, primary_key, properties, security, provenance)
                VALUES
                  ('ri.person.projection', 'Person', '{}',
                   '{"status":"active","salaryBand":"B5"}', '{"classification":"internal"}', '{}')
                """
            )
        )
        conn.execute(
            text(
                """
                INSERT INTO outbox (topic, payload)
                VALUES ('ontology.edits.applied', '{}')
                """
            )
        )
        conn.execute(
            text(
                """
                INSERT INTO object_search_projection
                  (rid, type, primary_key, properties, security, deleted, projected_outbox_id)
                VALUES
                  ('ri.person.projection', 'Person', '{}',
                   '{"status":"active","salaryBand":"B5"}', '{"classification":"internal"}', 0, 1)
                """
            )
        )

    command.upgrade(cfg, "head")

    with engine.connect() as conn:
        classifications = conn.execute(
            text(
                """
                SELECT property_classifications
                FROM object_search_projection
                WHERE rid = 'ri.person.projection'
                """
            )
        ).scalar_one()
    if isinstance(classifications, str):
        classifications = json.loads(classifications)

    assert classifications["status"] == "internal"
    assert classifications["salaryBand"] == "confidential"


def test_projection_security_token_migration_backfills_existing_rows(tmp_path: Path) -> None:
    database_url = f"sqlite:///{tmp_path / 'projection_tokens.db'}"
    cfg = _alembic_config(database_url)
    engine = create_engine(database_url)

    command.upgrade(cfg, "0010_projection_prop_classes")
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO object_type (key, display_name, definition) VALUES ('Asset', 'Asset', '{}')"))
        conn.execute(
            text(
                """
                INSERT INTO obj (rid, type, primary_key, properties, security, provenance)
                VALUES
                  ('ri.asset.tokenized', 'Asset', '{}', '{}',
                   '{"classification":"secret","compartments":["project-x"]}', '{}')
                """
            )
        )
        conn.execute(text("INSERT INTO outbox (topic, payload) VALUES ('ontology.edits.applied', '{}')"))
        conn.execute(
            text(
                """
                INSERT INTO object_search_projection
                  (rid, type, primary_key, properties, property_classifications, security, deleted, projected_outbox_id)
                VALUES
                  ('ri.asset.tokenized', 'Asset', '{}', '{}', '{}',
                   '{"classification":"secret","compartments":["project-x"]}', 0, 1)
                """
            )
        )

    command.upgrade(cfg, "head")

    with engine.connect() as conn:
        row = (
            conn.execute(
                text(
                    """
                SELECT security_tokens, security_token_count
                FROM object_search_projection
                WHERE rid = 'ri.asset.tokenized'
                """
                )
            )
            .mappings()
            .one()
        )
    tokens = row["security_tokens"]
    if isinstance(tokens, str):
        tokens = json.loads(tokens)

    assert tokens == ["classification:secret", "compartment:project-x"]
    assert row["security_token_count"] == 2


def test_initial_migration_renders_postgres_offline_sql(capsys) -> None:
    cfg = _alembic_config("postgresql+psycopg://ontology:ontology@localhost:5432/ontology")

    command.upgrade(cfg, "head", sql=True)

    rendered = capsys.readouterr().out
    assert "id BIGSERIAL NOT NULL" in rendered
    assert "CREATE INDEX ix_obj_properties_gin ON obj USING gin" in rendered
    assert "CREATE UNIQUE INDEX uq_edit_log_idempotency_key" in rendered
    assert "ALTER TABLE obj ENABLE ROW LEVEL SECURITY" in rendered
    assert "ALTER TABLE obj FORCE ROW LEVEL SECURITY" in rendered
    assert "current_setting('app.clearance', true)" in rendered
    assert "current_setting('app.tenant_key', true)" in rendered
    assert "CREATE INDEX ix_obj_tenant_type ON obj (tenant_key, type)" in rendered
    assert "REVOKE UPDATE, DELETE ON audit_log FROM PUBLIC" in rendered
    assert "CREATE TRIGGER audit_log_no_update_delete" in rendered
    assert "CREATE TABLE source_registry" in rendered
    assert "CREATE TABLE mapping_spec" in rendered
    assert "REVOKE UPDATE, DELETE ON mapping_spec FROM PUBLIC" in rendered
    assert "CREATE TRIGGER mapping_spec_no_update_delete" in rendered
    assert "CREATE TABLE raw_batch" in rendered
    assert "CREATE TABLE raw_row" in rendered
    assert "REVOKE UPDATE, DELETE ON raw_batch, raw_row FROM PUBLIC" in rendered
    assert "CREATE TRIGGER raw_batch_no_update_delete" in rendered
    assert "CREATE TABLE raw_quality_decision" in rendered
    assert "REVOKE UPDATE, DELETE ON raw_quality_decision FROM PUBLIC" in rendered
    assert "CREATE TABLE entity_resolution_candidate" in rendered
    assert "ck_er_candidate_distinct_rids" in rendered
    assert "ck_er_candidate_confidence_range" in rendered
    assert "ALTER TABLE entity_resolution_candidate ADD COLUMN relation" in rendered
    assert "CREATE TABLE projection_checkpoint" in rendered
    assert "CREATE TABLE object_search_projection" in rendered
    assert "ALTER TABLE object_search_projection ADD COLUMN property_classifications" in rendered
    assert "ALTER TABLE object_search_projection ADD COLUMN security_tokens" in rendered
    assert "ALTER TABLE object_search_projection ADD COLUMN security_token_count" in rendered
    assert "CREATE TABLE graph_link_projection" in rendered
    assert "ix_graph_link_projection_to_rid" in rendered
    assert "projection.graph.backfill" in rendered
    assert "INSERT INTO graph_link_projection" in rendered
    assert "current_setting('app.object_types', true)" in rendered
    assert "graph_link_projection.deleted = false" in rendered
    assert "ALTER TABLE graph_link_projection ENABLE ROW LEVEL SECURITY" in rendered
    assert "CREATE POLICY graph_link_projection_visibility" in rendered
    assert "CREATE INDEX ix_outbox_published_id" in rendered
    assert "ALTER TABLE object_search_projection ENABLE ROW LEVEL SECURITY" in rendered
    assert "CREATE POLICY object_search_projection_visibility" in rendered
    assert "CREATE TABLE agent_tool_binding" in rendered
    assert "ck_agent_tool_binding_autonomy" in rendered
    assert "CREATE TABLE ontology_vector_projection" in rendered
    assert "ix_ontology_vector_projection_projected_outbox_id" in rendered
    assert "ALTER TABLE ontology_vector_projection ENABLE ROW LEVEL SECURITY" in rendered
    assert "CREATE POLICY ontology_vector_projection_visibility" in rendered
    assert "ix_object_search_projection_tenant_type" in rendered
    assert "ix_ontology_vector_projection_tenant_type" in rendered
    assert "ix_graph_link_projection_tenant_type" in rendered
    assert "ix_graph_link_projection_tenant_from_type_deleted" in rendered
    assert "ix_graph_link_projection_tenant_to_type_deleted" in rendered
    assert "ix_graph_link_projection_tenant_from_deleted" in rendered
    assert "ix_graph_link_projection_tenant_to_deleted" in rendered
    assert "ALTER TABLE approval_request ADD COLUMN idempotency_key" in rendered
    assert "uq_approval_request_pending_idempotency_key" in rendered
    assert "uq_ontology_schema_change_unique_status" in rendered
    assert "ALTER TABLE ontology_branch ADD COLUMN base_schema_versions" in rendered
    assert "CREATE TABLE deployment_site" in rendered
    assert "CREATE TABLE deployment_health_evidence" in rendered
    assert "REVOKE UPDATE, DELETE ON deployment_health_evidence FROM PUBLIC" in rendered
    assert "CREATE TRIGGER deployment_health_evidence_no_update_delete" in rendered
    assert "CREATE TABLE deployment_recovery_plan" in rendered
    assert "CREATE TABLE deployment_recovery_run" in rendered
    assert "REVOKE UPDATE, DELETE ON deployment_recovery_run FROM PUBLIC" in rendered
    assert "CREATE TRIGGER deployment_recovery_run_no_update_delete" in rendered
    assert "CREATE TABLE compliance_evidence_bundle" in rendered
    assert "REVOKE UPDATE, DELETE ON compliance_evidence_bundle FROM PUBLIC" in rendered
    assert "CREATE TRIGGER compliance_evidence_bundle_no_update_delete" in rendered
    assert "ALTER TABLE deployment_site ENABLE ROW LEVEL SECURITY" in rendered
    assert "CREATE POLICY deployment_site_tenant_isolation" in rendered
    assert "ALTER TABLE deployment_health_evidence ENABLE ROW LEVEL SECURITY" in rendered
    assert "CREATE POLICY deployment_health_evidence_tenant_isolation" in rendered
    assert "ALTER TABLE deployment_recovery_plan ENABLE ROW LEVEL SECURITY" in rendered
    assert "CREATE POLICY deployment_recovery_plan_tenant_isolation" in rendered
    assert "ALTER TABLE deployment_recovery_run ENABLE ROW LEVEL SECURITY" in rendered
    assert "CREATE POLICY deployment_recovery_run_tenant_isolation" in rendered
    assert "ALTER TABLE compliance_evidence_bundle ENABLE ROW LEVEL SECURITY" in rendered
    assert "CREATE POLICY compliance_evidence_bundle_tenant_isolation" in rendered
    assert "fk_deployment_health_site_tenant" in rendered
    assert "fk_recovery_run_plan_tenant" in rendered
    assert "ALTER TABLE deployment_health_evidence ADD COLUMN evidence_hash" in rendered
    assert "ALTER TABLE deployment_recovery_run ADD COLUMN evidence_hash" in rendered
    assert "ALTER TABLE compliance_evidence_bundle ADD COLUMN evidence_hash" in rendered
    assert "CREATE TABLE agent_autonomy_eval_gate" in rendered
    assert "ck_agent_autonomy_eval_gate_tier" in rendered
    assert "ck_agent_autonomy_eval_gate_status" in rendered
    assert "ix_agent_autonomy_eval_gate_lookup" in rendered
    assert "REVOKE UPDATE, DELETE ON agent_autonomy_eval_gate FROM PUBLIC" in rendered
    assert "ALTER TABLE agent_autonomy_eval_gate ENABLE ROW LEVEL SECURITY" in rendered
    assert "ALTER TABLE agent_autonomy_eval_gate FORCE ROW LEVEL SECURITY" in rendered
    assert "CREATE TABLE agent_eval_report" in rendered
    assert "ck_agent_eval_report_status" in rendered
    assert "ix_agent_eval_report_lookup" in rendered
    assert "REVOKE UPDATE, DELETE ON agent_eval_report FROM PUBLIC" in rendered
    assert "ALTER TABLE agent_eval_report ENABLE ROW LEVEL SECURITY" in rendered
    assert "ALTER TABLE agent_eval_report FORCE ROW LEVEL SECURITY" in rendered


def test_initial_migration_contains_postgres_production_ddl() -> None:
    migration_sql = (PROJECT_ROOT / "migrations" / "versions" / "0001_initial_production_schema.py").read_text(
        encoding="utf-8"
    )

    assert 'postgresql_using="gin"' in migration_sql
    assert "ALTER TABLE obj ENABLE ROW LEVEL SECURITY" in migration_sql
    assert "ALTER TABLE obj FORCE ROW LEVEL SECURITY" in migration_sql
    assert "CREATE POLICY obj_visibility" in migration_sql
    assert "REVOKE UPDATE, DELETE ON audit_log" in migration_sql


def test_alembic_revision_ids_fit_postgres_version_table() -> None:
    revision_pattern = re.compile(r'^(?:revision|down_revision)\s*=\s*"([^"]+)"$', re.MULTILINE)
    oversized: list[str] = []
    for migration in (PROJECT_ROOT / "migrations" / "versions").glob("*.py"):
        for revision in revision_pattern.findall(migration.read_text(encoding="utf-8")):
            if len(revision) > 32:
                oversized.append(f"{migration.name}:{revision}")

    assert oversized == []
