"""End-to-end orchestration checks for withdrawal and print-room handoff."""
import sys
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.enums import Verdict
from src.errors import Problem
from src.schemas.reviews import ReviewInput
from tests.fakes import FakeConn, MemoryStore, checksum_of, install


ANALYST = uuid4()
REVIEWER = uuid4()
PRINTROOM = uuid4()
SIGNS = ["tote-la-001", "tote-la-007", "tote-la-020"]


def make_rows(signs):
    return [{"id": s, "contrast": 50.0, "wrinkle_pct": 5.0, "scan_ms": 200.0,
             "print_age": 10.0, "relabel": 1} for s in signs]


def make_run(store, signs, eligible=True):
    run_id = uuid4()
    f1 = 0.81 if eligible else 0.40
    records = [
        {"id": s, "reprint_probability": 0.72, "requested_reprint": 1,
         "recommendation": "reprint", "review": True}
        for s in signs
    ]
    store.runs[run_id] = {
        "id": run_id, "dataset_id": uuid4(), "created_by": ANALYST, "state": "succeeded",
        "parameters": {"rounds": 28}, "attempts": 1, "stale": False, "request_key": None,
        "claim_token": None, "lease_until": None, "failure": None, "created_at": "now",
        "finished_at": "now",
        "report": {
            "dataset_sha256": "deadbeef", "observations": len(signs),
            "metrics": {"holdout_f1": f1, "active_rounds": 12},
            "diagnostics": {"estimator_weights": [0.1]},
            "handoff": {"metric": "holdout_f1", "operator": ">=", "threshold": 0.65,
                        "observed": f1, "eligible": eligible,
                        "action": "queue_tote_reprints" if eligible else "rescan_tote_labels",
                        "review_ids": list(signs)},
            "artifact": {"columns": ["id", "reprint_probability", "requested_reprint",
                                     "recommendation", "review"], "records": records},
        },
    }
    return run_id


_CURRENT_STORE = None


def patched(store, module_name):
    global _CURRENT_STORE
    _CURRENT_STORE = store
    module = __import__(f"src.services.{module_name}", fromlist=["_"])
    fakes = install(module.__dict__, store)
    for attr, fake in fakes.items():
        setattr(module, attr, fake)

    class _Pool:
        def connection(self_inner):
            return FakeConn(_CURRENT_STORE)

    setattr(module, "pool", _Pool())
    return module


def fresh_store():
    store = MemoryStore()
    for sign in SIGNS:
        dataset_id = uuid4()
        store.datasets[dataset_id] = {
            "id": dataset_id, "name": f"batch-{sign}", "checksum": checksum_of(make_rows([sign])),
            "rows": make_rows([sign]), "row_count": 1, "created_by": ANALYST, "created_at": "now",
        }
    return store


def test_withdrawal_clears_batches_runs_and_stops_open_orders():
    store = fresh_store()
    run_id = make_run(store, SIGNS)

    reviews_mod = patched(store, "reviews")
    store.reviews[run_id] = {"run_id": run_id, "verdict": "approve"}
    printroom = patched(store, "printroom")
    withdrawals = patched(store, "withdrawals")

    # An approved, eligible run is dispatched to the print room.
    dispatched = printroom.dispatch(run_id, PRINTROOM)
    assert dispatched["created"] == 3
    open_orders = printroom.list_orders(None, 100, 0)
    target = next(o for o in open_orders if o["label_sign"] == "tote-la-007")
    assert target["state"] == "open"

    # A different sign is received before withdrawal: its receipt must survive.
    other = next(o for o in open_orders if o["label_sign"] == "tote-la-001")
    printroom.receive(other["id"], "signed and printed per advice", PRINTROOM)

    # Withdraw the physical sign by its real label number.
    result = withdrawals.withdraw("tote-la-007", "label damaged beyond rescanning", ANALYST)
    assert result["created"] is True
    assert result["affected_runs"] == 1
    assert result["stopped_dispatches"] == 1

    # Observations of that sign are gone from every batch.
    assert all(all(r["id"] != "tote-la-007" for r in d["rows"]) for d in store.datasets.values())
    # Per-label scores are removed but aggregate metrics remain.
    run = store.runs[run_id]
    assert [r["id"] for r in run["report"]["artifact"]["records"]] == ["tote-la-001", "tote-la-020"]
    assert "tote-la-007" not in run["report"]["handoff"]["review_ids"]
    assert run["report"]["metrics"]["holdout_f1"] == 0.81
    # The run is invalidated and can no longer be reviewed/released.
    assert run["stale"] is True

    # The open order for the withdrawn sign is stopped; receiving it now fails.
    stopped = printroom.list_orders(None, 100, 0)
    stopped_order = next(o for o in stopped if o["label_sign"] == "tote-la-007")
    assert stopped_order["state"] == "stopped"
    try:
        printroom.receive(stopped_order["id"], "late receipt", PRINTROOM)
        raise AssertionError("receiving a stopped order must fail")
    except Problem as error:
        assert error.code == "dispatch_stopped"

    # The already-received order still executes per the original advice, and its
    # read-back verifies recommendation + score while never echoing measurements.
    readback = printroom.readback(other["id"])
    assert readback["recommendation"] == "reprint"
    assert readback["accepted_f1"] == 0.81
    assert readback["acceptance_metric"] == "holdout_f1"
    assert readback["receipt_note"] == "signed and printed per advice"
    assert "reprint_probability" not in readback

    # Audit trail records the withdrawal.
    assert any(e["action"] == "label.withdrawn" and e["resource"] == "tote-la-007" for e in store.audit)


def test_repeat_withdrawal_is_idempotent_and_does_not_double_count():
    store = fresh_store()
    make_run(store, SIGNS)
    withdrawals = patched(store, "withdrawals")
    first = withdrawals.withdraw("tote-la-020", "first withdrawal reason text", ANALYST)
    second = withdrawals.withdraw("tote-la-020", "different later reason text", ANALYST)
    assert first["created"] is True
    assert second["created"] is False
    assert second["withdrawn"]["reason"] == "first withdrawal reason text"
    assert len(store.withdrawn) == 1


def test_retrain_on_surviving_samples_and_revalidate_restores_handoff():
    store = fresh_store()
    old_run = make_run(store, SIGNS)
    withdrawals = patched(store, "withdrawals")
    reviews_mod = patched(store, "reviews")
    printroom = patched(store, "printroom")

    withdrawals.withdraw("tote-la-007", "withdrawal reason for retraining", ANALYST)
    assert store.runs[old_run]["stale"] is True

    # The stale run cannot be approved.
    bad = ReviewInput(verdict=Verdict.APPROVE, note="trying to approve stale run anyway")
    try:
        reviews_mod.decide(old_run, REVIEWER, bad)
        raise AssertionError("stale run review must be blocked")
    except Problem as error:
        assert error.code == "run_stale"

    # A fresh run trained only on surviving samples passes the gate.
    surviving = [s for s in SIGNS if s != "tote-la-007"]
    new_run = make_run(store, surviving, eligible=True)
    assert store.runs[new_run]["stale"] is False
    review = ReviewInput(verdict=Verdict.APPROVE, note="retrained on surviving samples, gate met")
    decided = reviews_mod.decide(new_run, REVIEWER, review)
    assert decided["verdict"] == "approve"

    # Handoff is restored and the withdrawn sign is absent from new dispatches.
    dispatched = printroom.dispatch(new_run, PRINTROOM)
    assert dispatched["created"] == 2
    signs = {o["label_sign"] for o in printroom.list_orders(None, 100, 0)}
    assert "tote-la-007" not in signs and signs == set(surviving)


def test_late_finishing_old_run_never_persists_withdrawn_scores():
    store = fresh_store()
    # Withdraw before the queued job finishes.
    withdrawals = patched(store, "withdrawals")
    withdrawals.withdraw("tote-la-007", "withdrawn while job was queued", ANALYST)

    # A queued run still names the withdrawn sign in its eventual output.
    run_id = uuid4()
    store.runs[run_id] = {
        "id": run_id, "dataset_id": next(iter(store.datasets)), "created_by": ANALYST,
        "state": "queued", "parameters": {"rounds": 28}, "attempts": 0, "stale": False,
        "request_key": None, "claim_token": None, "lease_until": None, "failure": None,
        "created_at": "now", "finished_at": None, "report": None,
    }
    compute = patched(store, "compute")

    # Stub the algorithm to return output that still mentions the withdrawn sign.
    def fake_evaluate(rows, params):
        return {
            "metrics": {"holdout_f1": 0.9, "active_rounds": 9},
            "diagnostics": {"estimator_weights": [0.2]},
            "records": [
                {"id": s, "reprint_probability": 0.9, "requested_reprint": 1,
                 "recommendation": "reprint", "review": True}
                for s in SIGNS
            ],
        }
    compute.algorithm = SimpleNamespace(evaluate=fake_evaluate)
    compute.decision = __import__("src.domain.decision", fromlist=["_"])

    # The dataset rows no longer contain the sign, but simulate the late job's
    # stale output by forcing the retrieval to include it.
    original_retrieve = compute.datasets.retrieve
    compute.datasets.retrieve = lambda conn, ds_id: {
        **original_retrieve(conn, ds_id),
        "rows": make_rows(SIGNS), "row_count": len(SIGNS), "checksum": "late",
    }
    compute.process_one()

    run = store.runs[run_id]
    assert run["state"] == "succeeded"
    # The withdrawn sign is neither scored nor present; the run is stale.
    assert all(r["id"] != "tote-la-007" for r in run["report"]["artifact"]["records"])
    assert run["stale"] is True


def test_reimporting_a_withdrawn_sign_is_rejected():
    store = fresh_store()
    withdrawals = patched(store, "withdrawals")
    import src.services.withdrawals as service_module
    service_module.withdrawals = withdrawals.withdrawals  # point the helper at the fakes

    withdrawals.withdraw("tote-la-001", "withdrawn before any reimport attempt", ANALYST)
    try:
        service_module.assert_not_withdrawn(object(), ["tote-la-001", "tote-la-099"])
        raise AssertionError("reimport of a withdrawn sign must be rejected")
    except Problem as error:
        assert error.code == "withdrawn_label"
        assert "tote-la-001" in error.detail
    # A clean import that avoids every tombstoned sign is allowed through.
    service_module.assert_not_withdrawn(object(), ["tote-la-050", "tote-la-051"])


def test_clean_run_is_not_marked_stale():
    store = fresh_store()
    run_id = uuid4()
    store.runs[run_id] = {
        "id": run_id, "dataset_id": next(iter(store.datasets)), "created_by": ANALYST,
        "state": "queued", "parameters": {"rounds": 28}, "attempts": 0, "stale": False,
        "request_key": None, "claim_token": None, "lease_until": None, "failure": None,
        "created_at": "now", "finished_at": None, "report": None,
    }
    compute = patched(store, "compute")
    from types import SimpleNamespace
    compute.algorithm = SimpleNamespace(evaluate=lambda rows, params: {
        "metrics": {"holdout_f1": 0.9, "active_rounds": 9},
        "diagnostics": {"estimator_weights": [0.2]},
        "records": [{"id": s, "reprint_probability": 0.9, "requested_reprint": 1,
                     "recommendation": "reprint", "review": True} for s in SIGNS]})
    compute.decision = __import__("src.domain.decision", fromlist=["_"])
    assert compute.process_one() is True
    run = store.runs[run_id]
    assert run["state"] == "succeeded" and run["stale"] is False
    assert {r["id"] for r in run["report"]["artifact"]["records"]} == set(SIGNS)
    assert store.audit[-1]["action"] == "run.succeeded"


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok -", name)
    print("all service orchestration checks passed")
