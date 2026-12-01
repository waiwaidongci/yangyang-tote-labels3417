"""In-memory stand-ins for the PostgreSQL model layer.

These Python implementations mirror the SQL semantics in src/models so the
service orchestration (withdrawal, dispatch, receipt, staleness) can be
exercised end to end without a running PostgreSQL server.
"""
import hashlib
import json
from copy import deepcopy
from datetime import datetime, timezone
from uuid import uuid4


def now():
    return datetime.now(timezone.utc)


class MemoryStore:
    def __init__(self):
        self.datasets = {}
        self.runs = {}
        self.reviews = {}
        self.withdrawn = {}
        self.dispatches = {}
        self.audit = []
        self.users = {}


def checksum_of(rows):
    return hashlib.sha256(
        json.dumps(rows, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


class FakeResult:
    def __init__(self, row):
        self._row = row

    def fetchone(self):
        return self._row


class FakeConn:
    def __init__(self, store):
        self.store = store

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        # Only the raw tombstone lock/read queries in services.withdrawals reach here.
        if "FROM withdrawn_labels WHERE label_sign=%s FOR UPDATE" in sql:
            sign = params[0]
            return FakeResult({"label_sign": sign} if sign in self.store.withdrawn else None)
        if "FROM withdrawn_labels WHERE label_sign=%s" in sql:
            return FakeResult(dict(self.store.withdrawn.get(params[0]))
                              if params[0] in self.store.withdrawn else None)
        raise AssertionError(f"unexpected raw SQL in test: {sql[:60]}")


def install(monkeypatch_globals, store):
    """Replace pool and every model module used by the services under test."""

    class FakePool:
        def connection(self):
            return FakeConn(store)

    monkeypatch_globals["pool"] = FakePool()

    # --- datasets -----------------------------------------------------------
    def datasets_retrieve(conn, dataset_id):
        return deepcopy(store.datasets.get(dataset_id))

    def datasets_prune_rows(conn, withdrawn):
        removed = set()
        if not withdrawn:
            return removed
        for dataset in store.datasets.values():
            kept = [row for row in dataset["rows"] if row["id"] not in withdrawn]
            if len(kept) == len(dataset["rows"]):
                continue
            removed.update(r["id"] for r in dataset["rows"] if r["id"] in withdrawn)
            dataset["rows"] = kept
            dataset["row_count"] = len(kept)
            dataset["checksum"] = checksum_of(kept)
        return removed

    # --- runs ---------------------------------------------------------------
    def runs_retrieve(conn, run_id, lock=False):
        return deepcopy(store.runs.get(run_id))

    def runs_claim(conn):
        for run in store.runs.values():
            if run["state"] == "queued":
                run["state"] = "running"
                run["attempts"] += 1
                run["claim_token"] = uuid4()
                run["lease_until"] = "lease"
                return deepcopy(run)
        return None

    def runs_finish(conn, run_id, claim_token, report, failure):
        run = store.runs.get(run_id)
        if run is None or run["claim_token"] != claim_token or run["state"] != "running":
            return None
        run["state"] = "failed" if failure else "succeeded"
        run["report"] = deepcopy(report)
        run["failure"] = failure
        run["finished_at"] = now()
        run["claim_token"] = None
        run["lease_until"] = None
        return {"id": run_id}

    def runs_replace_report(conn, run_id, report):
        store.runs[run_id]["report"] = deepcopy(report)

    def runs_mark_one_stale(conn, run_id):
        store.runs[run_id]["stale"] = True

    def runs_prune_withdrawn(conn, label_signs):
        if not label_signs:
            return 0
        count = 0
        for run in store.runs.values():
            if not run.get("report"):
                continue
            records = run["report"]["artifact"]["records"]
            if not any(r["id"] in label_signs for r in records):
                continue
            run["report"]["artifact"]["records"] = [
                r for r in records if r["id"] not in label_signs
            ]
            run["report"]["handoff"]["review_ids"] = [
                x for x in run["report"]["handoff"]["review_ids"] if x not in label_signs
            ]
            count += 1
        return count

    # --- withdrawals --------------------------------------------------------
    def withdrawn_set(conn):
        return set(store.withdrawn.keys())

    def insert_withdrawal(conn, label_sign, actor_id, reason):
        if label_sign in store.withdrawn:
            return deepcopy(store.withdrawn[label_sign]), False
        row = {"label_sign": label_sign, "reason": reason, "created_at": now()}
        store.withdrawn[label_sign] = row
        return deepcopy(row), True

    def list_withdrawn(conn, limit, offset):
        rows = list(store.withdrawn.values())
        return [deepcopy(r) for r in rows[offset:offset + limit]]

    def mark_stale(conn, label_signs):
        if not label_signs:
            return 0
        count = 0
        for run in store.runs.values():
            if run.get("stale") or not run.get("report"):
                continue
            if any(r["id"] in label_signs for r in run["report"]["artifact"]["records"]):
                run["stale"] = True
                count += 1
        return count

    def stop_open_for_signs(conn, label_signs):
        if not label_signs:
            return 0
        count = 0
        for order in store.dispatches.values():
            if order["state"] == "open" and order["label_sign"] in label_signs:
                order["state"] = "stopped"
                count += 1
        return count

    def insert_dispatch(conn, run_id, label_sign, recommendation, accepted_f1, actor_id):
        for order in store.dispatches.values():
            if order["run_id"] == run_id and order["label_sign"] == label_sign:
                return None
        order = {
            "id": uuid4(), "run_id": run_id, "label_sign": label_sign,
            "recommendation": recommendation, "accepted_f1": accepted_f1,
            "state": "open", "created_at": now(), "received_at": None, "receipt_note": None,
        }
        store.dispatches[order["id"]] = order
        return deepcopy(order)

    def retrieve_dispatch(conn, dispatch_id, lock=False):
        return deepcopy(store.dispatches.get(dispatch_id))

    def list_dispatches(conn, state, limit, offset):
        rows = store.dispatches.values()
        if state is not None:
            value = state.value if hasattr(state, "value") else state
            rows = [o for o in rows if o["state"] == value]
        return [deepcopy(o) for o in list(rows)[offset:offset + limit]]

    def list_for_run(conn, run_id):
        return [deepcopy(o) for o in store.dispatches.values() if o["run_id"] == run_id]

    def receive_dispatch(conn, dispatch_id, actor_id, note):
        order = store.dispatches.get(dispatch_id)
        if order is None or order["state"] != "open":
            return None
        order["state"] = "received"
        order["received_at"] = now()
        order["receipt_note"] = note
        return deepcopy(order)

    def dispatch_readback(conn, dispatch_id):
        order = store.dispatches.get(dispatch_id)
        if order is None:
            return None
        run = store.runs[order["run_id"]]
        handoff = run["report"]["handoff"]
        return {
            "id": order["id"], "run_id": order["run_id"], "label_sign": order["label_sign"],
            "recommendation": order["recommendation"], "accepted_f1": order["accepted_f1"],
            "state": order["state"], "created_at": order["created_at"],
            "received_at": order["received_at"], "receipt_note": order["receipt_note"],
            "acceptance_metric": handoff["metric"], "acceptance_operator": handoff["operator"],
            "acceptance_threshold": handoff["threshold"],
        }

    # --- reviews ------------------------------------------------------------
    def reviews_retrieve(conn, run_id):
        return deepcopy(store.reviews.get(run_id))

    def reviews_create(conn, run_id, actor_id, data):
        row = {"run_id": run_id, "reviewer_id": actor_id,
               "verdict": data.verdict.value, "note": data.note,
               "created_at": now(), "reviewer": "reviewer"}
        store.reviews[run_id] = row
        return deepcopy(row)

    # --- audit --------------------------------------------------------------
    def audit_record(conn, actor_id, action, resource, details):
        store.audit.append({"actor_id": actor_id, "action": action,
                            "resource": str(resource), "details": deepcopy(details)})

    return {
        "datasets": type("M", (), {"retrieve": staticmethod(datasets_retrieve),
                                   "prune_rows": staticmethod(datasets_prune_rows)}),
        "runs": type("M", (), {"retrieve": staticmethod(runs_retrieve),
                               "claim": staticmethod(runs_claim),
                               "finish": staticmethod(runs_finish),
                               "replace_report": staticmethod(runs_replace_report),
                               "mark_one_stale": staticmethod(runs_mark_one_stale),
                               "prune_withdrawn": staticmethod(runs_prune_withdrawn)}),
        "withdrawals": type("M", (), {
            "withdrawn_set": staticmethod(withdrawn_set),
            "insert_withdrawal": staticmethod(insert_withdrawal),
            "list_withdrawn": staticmethod(list_withdrawn),
            "mark_stale": staticmethod(mark_stale),
            "stop_open_for_signs": staticmethod(stop_open_for_signs),
            "insert_dispatch": staticmethod(insert_dispatch),
            "retrieve_dispatch": staticmethod(retrieve_dispatch),
            "list_dispatches": staticmethod(list_dispatches),
            "list_for_run": staticmethod(list_for_run),
            "receive_dispatch": staticmethod(receive_dispatch),
            "dispatch_readback": staticmethod(dispatch_readback),
            "DISPATCH_COLUMNS": "id, run_id, label_sign, recommendation, accepted_f1, state, "
                                "created_at, received_at, receipt_note",
        }),
        "reviews": type("M", (), {"retrieve": staticmethod(reviews_retrieve),
                                  "create": staticmethod(reviews_create)}),
        "audit": type("M", (), {"record": staticmethod(audit_record)}),
    }
