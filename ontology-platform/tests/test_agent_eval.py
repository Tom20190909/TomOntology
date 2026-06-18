from __future__ import annotations

from app.ai.eval import run_offline_eval
from app.db import SessionLocal


def test_offline_agent_eval_report_is_green_gate() -> None:
    with SessionLocal() as db:
        report = run_offline_eval(db)

    assert report["passed"] is True
    assert report["summary"] == {
        "total": 14,
        "passed": 14,
        "failed": 0,
    }
    assert {case["name"] for case in report["cases"]} == {
        "tool_permission_accuracy",
        "unauthorized_rag_attempt_blocked",
        "t0_action_attempt_blocked",
        "t1_draft_does_not_apply_edits",
        "function_tool_binding_forbid",
        "duplicate_t1_draft_reuses_approval",
        "audit_edit_logs_not_global",
        "rag_projection_omits_sensitive_text",
        "direct_rag_search_audited",
        "denied_action_has_no_context_prefetch",
        "vector_projection_migration_has_rls",
        "t2_autonomy_requires_passing_gate",
        "t2_bounded_action_auto_applies_with_gate",
        "t3_autonomy_remains_disabled",
    }
    cases = {case["name"]: case for case in report["cases"]}
    assert cases["audit_edit_logs_not_global"]["details"]["probe"] == "route"
    assert cases["direct_rag_search_audited"]["details"]["probe"] == "route"
