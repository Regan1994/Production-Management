"""Read-only assembly activity feed for the portal."""
from datetime import datetime, timezone


def utc_timestamp(value):
    if not value:
        raise ValueError("Missing start time")
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        # Existing application timestamps are stored in UTC.
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(timezone.utc).isoformat(timespec="seconds")


def active_work(db):
    rows = db.execute("""
        SELECT j.batch_id, j.model_name_snapshot, j.operator_name,
               j.assembly_stage, j.started_at, j.product_serial, j.planned_qty
        FROM job_run j
        JOIN production_batch b ON b.batch_id=j.batch_id
        WHERE j.status='started' AND j.finished_at IS NULL AND b.cancelled_at IS NULL
          AND NOT EXISTS (SELECT 1 FROM job_pause p WHERE p.job_run_id=j.job_run_id AND p.resumed_at IS NULL)
        ORDER BY j.id
    """)
    groups = {}
    for row in rows:
        started = utc_timestamp(row["started_at"])
        quantity = 1 if row["product_serial"] else row["planned_qty"]
        if not isinstance(quantity, int) or quantity <= 0:
            raise ValueError("Invalid planned quantity")
        key = (row["batch_id"], row["model_name_snapshot"], row["assembly_stage"],
               row["operator_name"], started)
        if key not in groups:
            groups[key] = {"person": row["operator_name"], "model": row["model_name_snapshot"],
                           "quantity": 0, "stage": row["assembly_stage"], "started_at": started}
        groups[key]["quantity"] += quantity
    return {"items": list(groups.values()),
            "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
