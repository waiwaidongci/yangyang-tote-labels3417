"""Print-room dispatch, receipt and read-back of reprint recommendations."""
from src.database import pool
from src.enums import DispatchState, RunState, Verdict
from src.errors import Problem
from src.models import audit, reviews, runs, withdrawals


def _load_published_run(conn, run_id, lock=False):
    run = runs.retrieve(conn, run_id, lock=lock)
    if run is None:
        raise Problem(404, "run_missing", "Run was not found.")
    if run["state"] != RunState.SUCCEEDED:
        raise Problem(409, "run_not_complete", "Dispatch requires a successful run.")
    if run["stale"]:
        raise Problem(409, "run_stale", "This run used withdrawn samples. Retrain and revalidate before dispatch.")
    review = reviews.retrieve(conn, run_id)
    if review is None or review["verdict"] != Verdict.APPROVE:
        raise Problem(409, "release_not_approved", "Dispatch requires reviewer approval.")
    if not run["report"]["handoff"]["eligible"]:
        raise Problem(409, "gate_not_met", "The run did not meet the handoff threshold.")
    return run


def dispatch(run_id, actor_id):
    """Create one open order per still-recommended sign on an approved, fresh run."""
    with pool.connection() as conn:
        run = _load_published_run(conn, run_id, lock=True)
        tombstoned = withdrawals.withdrawn_set(conn)
        handoff = run["report"]["handoff"]
        accepted_f1 = float(handoff["observed"])
        created_signs = []
        for record in run["report"]["artifact"]["records"]:
            sign = record["id"]
            if sign in tombstoned:
                # A sign withdrawn before dispatch is never offered to the print room.
                continue
            inserted = withdrawals.insert_dispatch(
                conn, run_id, sign, record["recommendation"], accepted_f1, actor_id,
            )
            if inserted is not None:
                created_signs.append(sign)
        audit.record(conn, actor_id, "dispatch.created", run_id,
                     {"orders": len(created_signs), "signs": created_signs})
        items = withdrawals.list_for_run(conn, run_id)
    return {"run_id": run_id, "accepted_f1": accepted_f1, "created": len(created_signs), "dispatches": items}


def receive(dispatch_id, note, actor_id):
    """Confirm receipt. Withdrawal that confirmed first has stopped the order."""
    with pool.connection() as conn:
        order = withdrawals.retrieve_dispatch(conn, dispatch_id, lock=True)
        if order is None:
            raise Problem(404, "dispatch_missing", "Dispatch order was not found.")
        if order["state"] == DispatchState.RECEIVED:
            raise Problem(409, "dispatch_already_received", "This order already has a receipt.")
        if order["state"] == DispatchState.STOPPED:
            raise Problem(409, "dispatch_stopped", "This order was stopped because its label sign was withdrawn.")
        updated = withdrawals.receive_dispatch(conn, dispatch_id, actor_id, note)
        if updated is None:
            raise Problem(409, "dispatch_not_open", "The order can no longer be received.")
        audit.record(conn, actor_id, "dispatch.received", dispatch_id, {"run_id": order["run_id"]})
        readback = withdrawals.dispatch_readback(conn, dispatch_id)
    return readback


def readback(dispatch_id):
    """Verify a receipt against the recommendation and score captured at issue."""
    with pool.connection() as conn:
        order = withdrawals.retrieve_dispatch(conn, dispatch_id)
        if order is None:
            raise Problem(404, "dispatch_missing", "Dispatch order was not found.")
        if order["state"] != DispatchState.RECEIVED:
            raise Problem(409, "receipt_missing", "Read-back requires a received order.")
        result = withdrawals.dispatch_readback(conn, dispatch_id)
    if result is None:
        raise Problem(404, "dispatch_missing", "Dispatch order was not found.")
    return result


def list_orders(state, limit, offset):
    with pool.connection() as conn:
        return withdrawals.list_dispatches(conn, state, limit, offset)
