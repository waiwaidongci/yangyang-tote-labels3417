import json
import logging

from src.database import pool
from src.domain import algorithm, decision
from src.domain.contract import Parameters
from src.domain.withdraw import artifact_names_withdrawn, prune_report
from src.models import audit, datasets, runs, withdrawals


logger = logging.getLogger(__name__)


def process_one():
    with pool.connection() as conn:
        job = runs.claim(conn)
        if job is None:
            return False
        dataset = datasets.retrieve(conn, job["dataset_id"])
        # Snapshot the tombstones before evaluating. Batch rows already exclude
        # withdrawn signs, so a normal computation cannot even score them.
        withdrawn_before = withdrawals.withdrawn_set(conn)
    report = None
    failure = None
    tainted = False
    try:
        parameters = Parameters.model_validate(job["parameters"])
        result = algorithm.evaluate(dataset["rows"], parameters)
        records = result["records"]
        if not records or any(set(record) != set(records[0]) for record in records):
            raise ValueError("Calculation returned inconsistent output rows.")
        report = {
            "dataset_sha256": dataset["checksum"],
            "observations": dataset["row_count"],
            "metrics": result["metrics"],
            "diagnostics": result["diagnostics"],
            "handoff": decision.handoff(result),
            "artifact": {"columns": list(records[0]), "records": records},
        }
        json.dumps(report, allow_nan=False)
    except ValueError as error:
        failure = str(error)[:300]
        report = None
    except Exception:
        logger.exception("Run %s failed", job["id"])
        failure = "Calculation failed. Review the runtime log and submit a new run."
        report = None

    with pool.connection() as conn:
        if report is not None:
            # Re-read tombstones inside the finish transaction so a withdrawal
            # confirmed while the job was running is observed as well. The raw
            # result is scrubbed before it is ever persisted: a withdrawn sign
            # never gets a stored per-label score, and the run is marked stale
            # so it cannot be reviewed or handed off until retrained.
            current = withdrawals.withdrawn_set(conn)
            tainted = artifact_names_withdrawn(report, current | withdrawn_before)
            if tainted:
                report, _ = prune_report(report, current | withdrawn_before)
        saved = runs.finish(conn, job["id"], job["claim_token"], report, failure)
        if saved and not failure:
            if tainted:
                runs.mark_one_stale(conn, job["id"])
            audit.record(
                conn, job["created_by"],
                "run.stale" if tainted else "run.succeeded", job["id"],
                {"attempt": job["attempts"], "withdrawn_pruned": tainted},
            )
        elif saved:
            audit.record(conn, job["created_by"], "run.failed", job["id"], {"attempt": job["attempts"]})
    return True
