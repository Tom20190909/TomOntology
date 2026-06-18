from app.entity_resolution.eval import run_entity_resolution_eval


def test_entity_resolution_eval_gate_reports_precision_and_recall() -> None:
    report = run_entity_resolution_eval()

    assert report["passed"] is True
    assert report["precision"] >= report["precision_threshold"]
    assert report["recall"] >= report["recall_threshold"]
    assert report["cases_total"] >= 4
    assert {case["id"] for case in report["cases"]} >= {
        "same-email-with-graph-context",
        "same-email-review",
        "low-signal-non-match",
        "conflicting-evidence-non-match",
    }
