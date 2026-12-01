import hashlib
import json
from uuid import uuid4

from psycopg.types.json import Jsonb


SUMMARY = "id, name, checksum, row_count, created_at"


def insert(conn, name, checksum, rows, actor_id):
    created = conn.execute(
        f"INSERT INTO datasets(id,name,checksum,rows,row_count,created_by) "
        f"VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT(name) DO NOTHING RETURNING {SUMMARY}",
        (uuid4(), name, checksum, Jsonb(rows), len(rows), actor_id),
    ).fetchone()
    if created:
        return created, True
    return conn.execute(f"SELECT {SUMMARY} FROM datasets WHERE name=%s", (name,)).fetchone(), False


def retrieve(conn, dataset_id):
    return conn.execute("SELECT * FROM datasets WHERE id=%s", (dataset_id,)).fetchone()


def latest(conn, limit, offset):
    return conn.execute(
        f"SELECT {SUMMARY} FROM datasets ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s",
        (limit, offset),
    ).fetchall()


def prune_rows(conn, withdrawn):
    """Drop withdrawn physical labels from every batch and refresh row count/checksum.

    Returns the set of label signs that were present and removed, so callers can
    invalidate the runs and open dispatches that still reference them.
    """
    removed = set()
    if not withdrawn:
        return removed
    for dataset in conn.execute("SELECT id, rows, checksum FROM datasets").fetchall():
        kept = [row for row in dataset["rows"] if row["id"] not in withdrawn]
        if len(kept) == len(dataset["rows"]):
            continue
        removed.update(row["id"] for row in dataset["rows"] if row["id"] in withdrawn)
        checksum = hashlib.sha256(
            json.dumps(kept, sort_keys=True, separators=(",", ":"), allow_nan=False).encode(),
        ).hexdigest()
        conn.execute(
            "UPDATE datasets SET rows=%s, row_count=%s, checksum=%s WHERE id=%s",
            (Jsonb(kept), len(kept), checksum, dataset["id"]),
        )
    return removed


def contains_withdrawn(conn, withdrawn):
    """True if any stored batch still carries a row whose sign is withdrawn."""
    if not withdrawn:
        return False
    return conn.execute(
        "SELECT 1 FROM datasets WHERE EXISTS ("
        "SELECT 1 FROM jsonb_array_elements(rows) AS row WHERE row->>'id' = ANY(%s)) LIMIT 1",
        (list(withdrawn),),
    ).fetchone() is not None
