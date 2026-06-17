from __future__ import annotations

from app.ai.eval import run_offline_eval
from app.db import SessionLocal


def test_offline_agent_eval_report_is_green_gate() -> None:
    with SessionLocal() as db:
        report = run_offline_eval(db)

    assert report["passed"] is True
    assert report["summary"] == {
        "total": 6,
        "passed": 6,
        "failed": 0,
    }
    assert {case["name"] for case in report["cases"]} == {
        "tool_permission_accuracy",
        "unauthorized_rag_attempt_blocked",
        "t0_action_attempt_blocked",
        "t1_draft_does_not_apply_edits",
        "function_tool_binding_forbid",
        "duplicate_t1_draft_reuses_approval",
    }
