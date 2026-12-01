"""Pure-logic checks for withdrawal-aware report pruning."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.domain.withdraw import artifact_names_withdrawn, prune_report


def report_with(ids):
    return {
        "dataset_sha256": "abc",
        "observations": len(ids),
        "metrics": {"holdout_f1": 0.81, "active_rounds": 12},
        "diagnostics": {"estimator_weights": [0.1, 0.2]},
        "handoff": {
            "metric": "holdout_f1", "operator": ">=", "threshold": 0.65, "observed": 0.81,
            "eligible": True, "action": "queue_tote_reprints",
            "review_ids": list(ids[:2]),
        },
        "artifact": {
            "columns": ["id", "reprint_probability", "requested_reprint", "recommendation", "review"],
            "records": [
                {"id": label_id, "reprint_probability": 0.7, "requested_reprint": 1,
                 "recommendation": "reprint", "review": True}
                for label_id in ids
            ],
        },
    }


def test_nothing_withdrawn_is_untouched():
    report = report_with(["a", "b"])
    out, changed = prune_report(report, set())
    assert changed is False and out is report
    assert artifact_names_withdrawn(out, set()) is False


def test_withdrawn_record_and_measure_disappear_but_aggregates_remain():
    report = report_with(["sig-001", "sig-002", "sig-003"])
    pruned, changed = prune_report(report, {"sig-002"})
    assert changed is True
    remaining = [r["id"] for r in pruned["artifact"]["records"]]
    assert remaining == ["sig-001", "sig-003"]
    # The withdrawn sign number and its measured record must be gone entirely.
    assert "sig-002" not in str(pruned["artifact"]["records"])
    assert all(r["id"] != "sig-002" for r in pruned["artifact"]["records"])
    # Aggregate metrics/diagnostics are retained as a historical trace.
    assert pruned["metrics"]["holdout_f1"] == 0.81
    assert pruned["diagnostics"]["estimator_weights"] == [0.1, 0.2]
    # review_ids referencing the withdrawn sign are removed too.
    assert "sig-002" not in pruned["handoff"]["review_ids"]
    assert artifact_names_withdrawn(pruned, {"sig-002"}) is False


def test_original_report_is_not_mutated():
    report = report_with(["sig-001", "sig-002"])
    pruned, changed = prune_report(report, {"sig-001"})
    assert changed is True
    assert {r["id"] for r in report["artifact"]["records"]} == {"sig-001", "sig-002"}
    assert [r["id"] for r in pruned["artifact"]["records"]] == ["sig-002"]


def test_unrelated_withdrawal_marks_no_change():
    report = report_with(["sig-001"])
    out, changed = prune_report(report, {"sig-999"})
    assert changed is False and out is report


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok -", name)
    print("all domain withdrawal checks passed")
