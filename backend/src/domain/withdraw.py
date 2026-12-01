"""Withdrawal-aware pruning of stored per-label computation output.

Aggregate metrics and diagnostics are intentionally retained as a historical
trace, but every per-label record (sign number and measured score) for a
withdrawn physical sign is removed. The run is separately flagged ``stale`` so
it cannot be reviewed, released, or treated as a trained/validated model until
a retrained run on the surviving samples passes the gate again.
"""


def artifact_names_withdrawn(report, withdrawn):
    records = (report or {}).get("artifact", {}).get("records", [])
    return any(record.get("id") in withdrawn for record in records)


def prune_report(report, withdrawn):
    """Return a copy of ``report`` with no per-label output for withdrawn signs."""
    if not report or not withdrawn:
        return report, False
    records = report["artifact"]["records"]
    kept = [record for record in records if record["id"] not in withdrawn]
    changed = len(kept) != len(records)
    if not changed:
        return report, False

    pruned = dict(report)
    artifact = dict(report["artifact"])
    artifact["records"] = kept
    pruned["artifact"] = artifact

    handoff = dict(report.get("handoff", {}))
    handoff["review_ids"] = [label_id for label_id in handoff.get("review_ids", []) if label_id not in withdrawn]
    pruned["handoff"] = handoff
    return pruned, True
