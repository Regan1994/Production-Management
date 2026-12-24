"""Import a manufacturing workbook into a local, reversible history archive."""
import argparse
import json
import sqlite3
from collections import Counter
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

from openpyxl import load_workbook

from .inspection import PROFILES, profile_for_model
from .inspection_export_layout import SOURCE_LAYOUTS


def serialise(value):
    return value.isoformat() if isinstance(value, (date, datetime)) else str(value)


def read_rows(path):
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        for layout in SOURCE_LAYOUTS:
            sheet = workbook[layout["name"]]
            for number, values in enumerate(sheet.iter_rows(
                min_row=layout["header_row"] + 1, values_only=True
            ), layout["header_row"] + 1):
                values = list(values[:len(layout["headers"])])
                if not any(v is not None and str(v).strip() for v in values):
                    continue
                yield layout, number, values
    finally:
        workbook.close()


def import_workbook(db, path, apply=False):
    rows = list(read_rows(path))
    serial_counts = Counter(str(v[0]).strip().casefold() for _, _, v in rows if v and v[0])
    machines = {r[1].strip().casefold(): (r[0], r[2]) for r in db.execute(
        "SELECT id,product_serial,model_name_snapshot FROM production_machine"
    )}
    stats = Counter(rows=len(rows))
    pending = []
    for layout, number, values in rows:
        serial = str(values[0] or "").strip()
        match = machines.get(serial.casefold())
        if not match:
            stats["archived_only"] += 1
            continue
        if serial_counts[serial.casefold()] != 1:
            stats["duplicate_serial"] += 1
            continue
        machine_id, model = match
        keys = PROFILES[layout["profile"]][1]
        allowed = set(PROFILES[profile_for_model(model)][1])
        for key, value in zip(keys, values[5:]):
            if key not in allowed or value is None or str(value).strip() == "":
                continue
            if key == "center_height":
                try:
                    height = Decimal(str(value))
                    if not height.is_finite() or height <= 0 or height * 1000 != (height * 1000).to_integral_value():
                        raise InvalidOperation
                    pending.append((machine_id, key, int(height * 1000)))
                except (InvalidOperation, ValueError):
                    stats["invalid_cells"] += 1
            else:
                pending.append((machine_id, key, str(value).strip()))
        stats["matched_machines"] += 1
    stats["measurement_cells"] = len(pending)
    if not apply:
        return stats
    now = datetime.now(timezone.utc).isoformat()
    with db:
        db.execute("""CREATE TABLE IF NOT EXISTS excel_history_row (
            sheet TEXT NOT NULL, row_number INTEGER NOT NULL, serial TEXT,
            values_json TEXT NOT NULL, imported_at TEXT NOT NULL,
            PRIMARY KEY(sheet,row_number))""")
        db.execute("DELETE FROM excel_history_row")
        db.executemany(
            "INSERT INTO excel_history_row VALUES(?,?,?,?,?)",
            ((l["name"], n, str(v[0] or "").strip(), json.dumps(v, ensure_ascii=False, default=serialise), now)
             for l, n, v in rows),
        )
        db.execute("DELETE FROM machine_inspection_metric")
        db.execute("""UPDATE production_machine SET center_height_microns=NULL,
            center_height_measured_at=NULL,center_height_measured_by=NULL""")
        for machine_id, key, value in pending:
            if key == "center_height":
                db.execute("""UPDATE production_machine SET center_height_microns=?,
                    center_height_measured_at=?,center_height_measured_by=? WHERE id=?""",
                    (value, now, "Excel 匯入", machine_id))
            else:
                db.execute("INSERT INTO machine_inspection_metric VALUES(?,?,?,?,?)",
                           (machine_id, key, value, now, "Excel 匯入"))
    return stats


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("workbook", type=Path)
    parser.add_argument("database", type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    with sqlite3.connect(args.database.resolve().as_uri() + "?mode=rw", uri=True) as connection:
        print(dict(import_workbook(connection, args.workbook, args.apply)))
