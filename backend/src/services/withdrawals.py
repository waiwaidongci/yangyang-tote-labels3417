"""Withdraw physical label signs across every batch that reused the same sign."""
from src.database import pool
from src.errors import Problem
from src.models import audit, datasets, runs, withdrawals


def withdraw(label_sign, reason, actor_id):
    with pool.connection() as conn:
        # Lock the tombstone row (or take a gap lock via the unique index) so a
        # concurrent print-room receipt and withdrawal are serialised: the first
        # confirmation wins, and both observe one consistent ordering.
        existing = conn.execute(
            "SELECT label_sign FROM withdrawn_labels WHERE label_sign=%s FOR UPDATE",
            (label_sign,),
        ).fetchone()
        if existing is not None:
            record = conn.execute(
                "SELECT label_sign, reason, created_at FROM withdrawn_labels WHERE label_sign=%s",
                (label_sign,),
            ).fetchone()
            return {"withdrawn": record, "created": False, "affected_runs": 0, "stopped_dispatches": 0}

        record, created = withdrawals.insert_withdrawal(conn, label_sign, actor_id, reason)

        # 1. Clear the observations of that sign out of every batch.
        removed = datasets.prune_rows(conn, {label_sign})
        # 2. Remove per-label scores from completed runs and invalidate them.
        affected_runs = withdrawals.mark_stale(conn, removed or {label_sign})
        pruned_runs = runs.prune_withdrawn(conn, removed or {label_sign})
        affected_runs = max(affected_runs, pruned_runs)
        # 3. Stop still-open print-room dispatches for the withdrawn sign.
        stopped = withdrawals.stop_open_for_signs(conn, removed or {label_sign})

        audit.record(
            conn, actor_id, "label.withdrawn", label_sign,
            {"reason": reason, "cleared_signs": sorted(removed),
             "affected_runs": affected_runs, "stopped_dispatches": stopped},
        )
    return {"withdrawn": record, "created": created,
            "affected_runs": affected_runs, "stopped_dispatches": stopped}


def list_withdrawn(limit, offset):
    with pool.connection() as conn:
        return withdrawals.list_withdrawn(conn, limit, offset)


def assert_not_withdrawn(conn, label_ids):
    """Reject ingestion that would reintroduce a withdrawn physical sign."""
    tombstoned = withdrawals.withdrawn_set(conn)
    blocked = sorted(set(label_ids) & tombstoned)
    if blocked:
        raise Problem(
            422, "withdrawn_label",
            "These label signs are withdrawn and cannot be re-imported: " + ", ".join(blocked),
        )
