"""HTTP-level checks for the new withdrawal and print-room endpoints."""
import sys
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient

from src.app import app
from src.enums import Role
from src.errors import Problem
from tests.fakes import MemoryStore, checksum_of
import tests.test_withdrawal_flow as flow


def build_client(store):
    flow.patched(store, "withdrawals")
    flow.patched(store, "printroom")
    flow.patched(store, "reviews")
    flow.patched(store, "compute")

    # Replace the pool on every real service module touched by the routers.
    from tests.fakes import FakeConn

    class _Pool:
        def connection(self_inner):
            return FakeConn(store)

    for module_name in ("withdrawals", "printroom", "reviews", "compute", "datasets", "runs", "triage", "exports"):
        module = __import__(f"src.services.{module_name}", fromlist=["_"])
        module.pool = _Pool()

    # No Redis in the test environment: quota always allows, wake-up is a no-op.
    import src.cache as cache
    cache.write_allowed = lambda *args, **kwargs: True
    cache.wake_worker = lambda *args, **kwargs: None
    import src.routes.datasets as datasets_route
    import src.routes.printroom as printroom_route
    import src.routes.runs as runs_route
    import src.routes.auth as auth_route
    for route_module in (datasets_route, printroom_route, runs_route, auth_route):
        route_module.write_allowed = cache.write_allowed

    from src import principal

    users = {
        Role.ANALYST: {"id": flow.ANALYST, "username": "analyst", "role": Role.ANALYST.value},
        Role.REVIEWER: {"id": flow.REVIEWER, "username": "reviewer", "role": Role.REVIEWER.value},
        Role.PRINTROOM: {"id": flow.PRINTROOM, "username": "printroom", "role": Role.PRINTROOM.value},
    }

    # Every role guard closes over the same current_user dependency; override it
    # once and switch the active role through this holder.
    active = {"role": Role.ANALYST}

    def current_user_override():
        return users[active["role"]]

    app.dependency_overrides[principal.current_user] = current_user_override
    return TestClient(app), users, active


def seeded_store():
    store = MemoryStore()
    for sign in flow.SIGNS:
        ds = uuid4()
        store.datasets[ds] = {"id": ds, "name": f"batch-{sign}", "checksum": checksum_of(flow.make_rows([sign])),
                              "rows": flow.make_rows([sign]), "row_count": 1,
                              "created_by": flow.ANALYST, "created_at": "now"}
    run_id = flow.make_run(store, flow.SIGNS)
    store.reviews[run_id] = {"run_id": run_id, "verdict": "approve", "note": "gate met",
                             "reviewer": "reviewer", "created_at": "now", "reviewer_id": flow.REVIEWER}
    return store, run_id


def test_withdraw_then_dispatch_receipt_and_readback_http():
    store, run_id = seeded_store()
    client, users, active = build_client(store)

    # The print room first dispatches from the fresh, approved, eligible run.
    active["role"] = Role.PRINTROOM
    dispatched = client.post(f"/api/print-dispatches/from-run/{run_id}")
    assert dispatched.status_code == 201, dispatched.text
    initial = {o["label_sign"]: o for o in dispatched.json()["dispatches"]}
    assert set(initial) == set(flow.SIGNS) and all(o["state"] == "open" for o in initial.values())

    # One order is received before any withdrawal; its receipt must be preserved.
    received = client.put(f"/api/print-dispatches/{initial['tote-la-001']['id']}/receipt",
                          json={"note": "printed exactly as advised on the receipt note"})
    assert received.status_code == 200, received.text

    # An analyst then withdraws a different physical label sign by its real number.
    active["role"] = Role.ANALYST
    response = client.post("/api/tote-labels/withdrawals",
                           json={"label_sign": "tote-la-007", "reason": "physical label damaged in transit"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["withdrawn"]["label_sign"] == "tote-la-007" and body["created"] is True
    assert body["stopped_dispatches"] == 1

    # The same guard the ingest route calls rejects re-importing the tombstoned sign.
    import src.services.withdrawals as wd
    wd.withdrawals = sys.modules["src.services.withdrawals"].withdrawals
    try:
        wd.assert_not_withdrawn(object(), ["tote-la-007", "tote-la-099"])
        raise AssertionError("expected withdrawn_label rejection")
    except Problem as error:
        assert error.code == "withdrawn_label"

    # Re-listing shows the withdrawn order stopped and the others untouched.
    orders = client.get("/api/print-dispatches").json()
    by_sign = {o["label_sign"]: o for o in orders}
    assert by_sign["tote-la-007"]["state"] == "stopped"
    assert by_sign["tote-la-001"]["state"] == "received"
    assert by_sign["tote-la-020"]["state"] == "open"

    # A print room cannot confirm the stopped order after withdrawal.
    active["role"] = Role.PRINTROOM
    refused = client.put(f"/api/print-dispatches/{by_sign['tote-la-007']['id']}/receipt",
                         json={"note": "late receipt after withdrawal happened"})
    assert refused.status_code == 409 and refused.json()["code"] == "dispatch_stopped"

    # The already-received order still executes per the original advice, and its
    # read-back verifies recommendation + score without any measured values.
    readback = client.get(f"/api/print-dispatches/{by_sign['tote-la-001']['id']}/readback")
    assert readback.status_code == 200, readback.text
    payload = readback.json()
    assert payload["recommendation"] == "reprint"
    assert payload["acceptance_metric"] == "holdout_f1"
    assert payload["accepted_f1"] == 0.81
    assert "reprint_probability" not in payload and payload["label_sign"] == "tote-la-001"
    app.dependency_overrides.clear()


def test_dispatch_and_receipt_routes_require_printroom_role():
    store, _run_id = seeded_store()
    client, users, active = build_client(store)
    active["role"] = Role.ANALYST  # not print-room

    # A non-print-room account is rejected on both mutating print-room routes.
    dispatch = client.post(f"/api/print-dispatches/from-run/{uuid4()}")
    assert dispatch.status_code == 403 and dispatch.json()["code"] == "forbidden"
    receipt = client.put(f"/api/print-dispatches/{uuid4()}/receipt", json={"note": "blocked attempt note"})
    assert receipt.status_code == 403 and receipt.json()["code"] == "forbidden"

    # Read-only listing remains reachable for any authenticated role.
    listed = client.get("/api/print-dispatches")
    assert listed.status_code == 200
    app.dependency_overrides.clear()


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok -", name)
    print("all HTTP checks passed")
