from app.entity_resolution.eval import run_entity_resolution_eval


def test_entity_resolution_eval_gate_reports_precision_and_recall() -> None:
    report = run_entity_resolution_eval()

    assert report["passed"] is True
    assert report["precision"] >= report["precision_threshold"]
    assert report["recall"] >= report["recall_threshold"]
    assert report["cases_total"] >= 4
    assert {case["id"] for case in report["cases"]} >= {
        "same-email-review",
        "different-email-non-match",
        "conflicting-evidence-non-match",
        "supersession-terminal-conflict",
    }
    cases = {case["id"]: case for case in report["cases"]}
    assert cases["same-email-review"]["observed_relation"] == "possibly_same_as"
    assert cases["different-email-non-match"]["observed_confidence"] < 0.5
    assert cases["conflicting-evidence-non-match"]["observed_relation"] == "conflicts_with"
    assert cases["supersession-terminal-conflict"]["observed_relation"] == "conflicts_with"
