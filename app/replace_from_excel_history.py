"""Replace local business records with the archived Excel manufacturing rows."""
import argparse
import json
import sqlite3
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

from .inspection import PROFILES, clean_measurement
from .inspection_export_layout import SOURCE_LAYOUTS


def plan(db):
    layouts = {item["name"]: item for item in SOURCE_LAYOUTS}
    records = []
    seen = set()
    for sheet, number, serial, raw in db.execute(
        "SELECT sheet,row_number,serial,values_json FROM excel_history_row ORDER BY sheet,row_number"
    ):
        values = json.loads(raw)
        serial = (serial or "").strip()
        if not serial:
            continue
        if serial.casefold() in seen:
            raise ValueError(f"重複製號 {serial}")
        seen.add(serial.casefold())
        layout = layouts[sheet]
        model = str(values[2] or "").strip()
        # The worksheet may cover multiple variants. Keep an explicit provisional
        # name when the source has no individual model.
        if not model:
            model = f"{sheet}（型號待確認）"
        metrics = {}
        for key, value in zip(PROFILES[layout["profile"]][1], values[5:-2]):
            if value is None or str(value).strip() in ("", "-----", "—", "-"):
                continue
            try:
                metrics[key] = clean_measurement(key, value)
            except ValueError:
                # Original value remains available in the source archive.
                metrics[key] = None
        records.append(dict(serial=serial, model=model, customer=str(values[1] or "").strip(),
                            order=str(values[4] or "").strip(), warranty=values[3],
                            completed=values[-2], note=values[-1], metrics=metrics,
                            sheet=sheet, row=number, profile=layout["profile"]))
    return records


def replace(db):
    records = plan(db)
    if not records:
        raise ValueError("沒有可匯入的製號")
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    db.execute("PRAGMA foreign_keys=ON")
    with db:
        db.execute("BEGIN IMMEDIATE")
        for table in ("machine_pairing", "machine_assignment", "machine_inspection_metric",
                      "production_machine", "sales_order_line", "sales_order", "barcode_record",
                      "scan_event", "job_run", "production_batch", "audit_log", "machine_master"):
            db.execute(f"DELETE FROM {table}")
        columns = {r[1] for r in db.execute("PRAGMA table_info(production_machine)")}
        for col in ("import_customer", "import_warranty", "import_sheet", "inspection_profile"):
            if col not in columns:
                db.execute(f"ALTER TABLE production_machine ADD COLUMN {col} TEXT")
        models = {r[0].casefold(): r[1] for r in db.execute("SELECT model_name,id FROM model_master")}
        orders = {}
        lines = {}
        quantities = Counter((r["order"].casefold(), r["model"].casefold()) for r in records if r["order"])
        for r in records:
            name = r["model"]
            model_key = name.casefold()
            if model_key not in models:
                code = name
                existing = db.execute("SELECT id FROM model_master WHERE model_code=? COLLATE NOCASE", (code,)).fetchone()
                if existing:
                    models[model_key] = existing[0]
                else:
                    models[model_key] = db.execute(
                        "INSERT INTO model_master(model_name,model_code,created_at,updated_at) VALUES(?,?,?,?)",
                        (name, code, now, now)).lastrowid
            model_id = models[model_key]
            code = db.execute("SELECT model_code FROM model_master WHERE id=?", (model_id,)).fetchone()[0]
            completed = str(r["completed"] or "")
            machine_id = db.execute(
                """INSERT INTO production_machine(product_serial,model_id,model_name_snapshot,model_code_snapshot,
                   completed_at,note,import_customer,import_warranty,import_sheet,inspection_profile,created_at,updated_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                (r["serial"], model_id, name, code, completed, r["note"], r["customer"],
                 str(r["warranty"] or ""), r["sheet"], r["profile"], now, now)).lastrowid
            for key, value in r["metrics"].items():
                if value is None:
                    continue
                if key == "center_height":
                    db.execute("""UPDATE production_machine SET center_height_microns=?,
                        center_height_measured_at=?,center_height_measured_by=? WHERE id=?""",
                        (round(float(value)*1000), completed or None, "Excel 匯入", machine_id))
                else:
                    db.execute("INSERT INTO machine_inspection_metric VALUES(?,?,?,?,?)",
                               (machine_id, key, value, completed or now, "Excel 匯入"))
            if r["order"]:
                order_key = r["order"].casefold()
                if order_key not in orders:
                    orders[order_key] = db.execute(
                        "INSERT INTO sales_order(order_no,customer_name,created_at,updated_at) VALUES(?,?,?,?)",
                        (r["order"], r["customer"] or None, now, now)).lastrowid
                line_key = (order_key, model_key)
                if line_key not in lines:
                    lines[line_key] = db.execute(
                        "INSERT INTO sales_order_line(order_id,model_id,required_qty,created_at,updated_at) VALUES(?,?,?,?,?)",
                        (orders[order_key], model_id, quantities[line_key], now, now)).lastrowid
                db.execute("INSERT INTO machine_assignment(machine_id,order_line_id,assigned_at,assigned_by) VALUES(?,?,?,?)",
                           (machine_id, lines[line_key], now, "Excel 匯入"))
        errors = db.execute("PRAGMA foreign_key_check").fetchall()
        if errors:
            raise ValueError(f"外鍵異常 {errors[:5]}")
    return {"machines": len(records), "orders": len(orders), "order_lines": len(lines)}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("database", type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    path = args.database.resolve()
    with sqlite3.connect(path.as_uri()+"?mode=rw", uri=True) as db:
        if not args.apply:
            rows = plan(db)
            print({"machines": len(rows), "provisional": sum("（型號待確認）" in r["model"] for r in rows)})
            return
        backup = path.parent / "backups" / ("pre_replace_" + datetime.now().strftime("%Y%m%d_%H%M%S_%f") + ".db")
        backup.parent.mkdir(exist_ok=True)
        with sqlite3.connect(backup) as target:
            db.backup(target)
            if target.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("備份檢查失敗")
        print("Backup:", backup)
        print(replace(db))
        print("Integrity:", db.execute("PRAGMA integrity_check").fetchone()[0])


if __name__ == "__main__":
    main()
