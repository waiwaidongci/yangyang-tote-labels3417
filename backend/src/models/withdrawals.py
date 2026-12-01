"""Tombstones for withdrawn physical label signs and print-room dispatches."""
from uuid import uuid4

from src.enums import DispatchState


WITHDRAWN_SUMMARY = "label_sign, reason, created_at"
DISPATCH_COLUMNS = (
    "id, run_id, label_sign, recommendation, accepted_f1, state, "
    "created_at, received_at, receipt_note"
)


# --- Withdrawn label tombstones ------------------------------------------------

def withdrawn_set(conn):
    """All currently withdrawn physical label signs, shared across batches."""
    rows = conn.execute("SELECT label_sign FROM withdrawn_labels").fetchall()
    return {row["label_sign"] for row in rows}


def insert_withdrawal(conn, label_sign, actor_id, reason):
    """Insert one tombstone. Returns (row, created).

    ON CONFLICT makes a repeat withdrawal idempotent: the first confirmation
    wins and later requests read back the existing record.
    """
    created = conn.execute(
        "INSERT INTO withdrawn_labels(label_sign, withdrawn_by, reason) "
        "VALUES (%s,%s,%s) ON CONFLICT (label_sign) DO NOTHING "
        f"RETURNING {WITHDRAWN_SUMMARY}",
        (label_sign, actor_id, reason),
    ).fetchone()
    if created is not None:
        return created, True
    return conn.execute(
        f"SELECT {WITHDRAWN_SUMMARY} FROM withdrawn_labels WHERE label_sign=%s",
        (label_sign,),
    ).fetchone(), False


def list_withdrawn(conn, limit, offset):
    return conn.execute(
        f"SELECT {WITHDRAWN_SUMMARY} FROM withdrawn_labels "
        "ORDER BY created_at DESC, label_sign LIMIT %s OFFSET %s",
        (limit, offset),
    ).fetchall()


# --- Run staleness -------------------------------------------------------------

def mark_stale(conn, label_signs):
    """Invalidate every run whose stored per-label artifact names a withdrawn sign."""
    if not label_signs:
        return 0
    result = conn.execute(
        "UPDATE runs SET stale=true WHERE stale=false AND report IS NOT NULL AND "
        "EXISTS (SELECT 1 FROM jsonb_array_elements(report->'artifact'->'records') AS record "
        "WHERE record->>'id' = ANY(%s))",
        (list(label_signs),),
    )
    return result.rowcount


# --- Print-room dispatches -----------------------------------------------------

def insert_dispatch(conn, run_id, label_sign, recommendation, accepted_f1, actor_id):
    return conn.execute(
        "INSERT INTO print_dispatches(id,run_id,label_sign,recommendation,accepted_f1,created_by) "
        "VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT (run_id,label_sign) DO NOTHING "
        f"RETURNING {DISPATCH_COLUMNS}",
        (uuid4(), run_id, label_sign, recommendation, accepted_f1, actor_id),
    ).fetchone()


def stop_open_for_signs(conn, label_signs):
    """Stop still-open dispatch orders that name a withdrawn sign. Receipts stay."""
    if not label_signs:
        return 0
    result = conn.execute(
        "UPDATE print_dispatches SET state=%s WHERE state=%s AND label_sign = ANY(%s)",
        (DispatchState.STOPPED.value, DispatchState.OPEN.value, list(label_signs)),
    )
    return result.rowcount


def retrieve_dispatch(conn, dispatch_id, lock=False):
    statement = f"SELECT * FROM print_dispatches WHERE id=%s"
    if lock:
        statement += " FOR UPDATE"
    return conn.execute(statement, (dispatch_id,)).fetchone()


def list_dispatches(conn, state, limit, offset):
    if state is None:
        query = f"SELECT {DISPATCH_COLUMNS} FROM print_dispatches"
        args = ()
    else:
        query = f"SELECT {DISPATCH_COLUMNS} FROM print_dispatches WHERE state=%s"
        args = (state.value if isinstance(state, DispatchState) else state,)
    return conn.execute(
        query + " ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s",
        (*args, limit, offset),
    ).fetchall()


def list_for_run(conn, run_id):
    return conn.execute(
        f"SELECT {DISPATCH_COLUMNS} FROM print_dispatches WHERE run_id=%s ORDER BY id",
        (run_id,),
    ).fetchall()


def receive_dispatch(conn, dispatch_id, actor_id, note):
    """Confirm receipt. Only an open order can be received; stopped ones are refused."""
    return conn.execute(
        "UPDATE print_dispatches SET state=%s, received_at=now(), receipt_by=%s, receipt_note=%s "
        f"WHERE id=%s AND state=%s RETURNING {DISPATCH_COLUMNS}",
        (DispatchState.RECEIVED.value, actor_id, note, dispatch_id, DispatchState.OPEN.value),
    ).fetchone()


def dispatch_readback(conn, dispatch_id):
    """Join the receipt to the run recommendation and acceptance score at issue time.

    The run report itself is not read for per-label output, so a withdrawn sign
    number or its measured values can never be echoed through the read-back.
    """
    return conn.execute(
        """SELECT d.id, d.run_id, d.label_sign, d.recommendation, d.accepted_f1,
                  d.state, d.created_at, d.received_at, d.receipt_note,
                  r.report->'handoff'->>'metric' AS acceptance_metric,
                  r.report->'handoff'->>'operator' AS acceptance_operator,
                  (r.report->'handoff'->>'threshold')::double precision AS acceptance_threshold
           FROM print_dispatches d JOIN runs r ON r.id=d.run_id
           WHERE d.id=%s""",
        (dispatch_id,),
    ).fetchone()
