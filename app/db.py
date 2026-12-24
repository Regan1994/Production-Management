import sqlite3
from datetime import datetime, timezone

from flask import current_app, g

from .ttj import TTJ_COMBINED_GROUPS


SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS model_master (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    model_name TEXT NOT NULL,
    model_code TEXT NOT NULL UNIQUE,
    serial_prefix TEXT NOT NULL DEFAULT '',
    pairing_role TEXT NOT NULL DEFAULT 'none' CHECK(pairing_role IN ('none','body','tailstock')),
    pairing_group TEXT,
    description TEXT,
    sort_order INTEGER NOT NULL DEFAULT 0,
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS assembly_worker (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL COLLATE NOCASE UNIQUE,
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS machine_master (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    model_id INTEGER NOT NULL REFERENCES model_master(id),
    display_no TEXT NOT NULL,
    number_prefix TEXT,
    number_value INTEGER,
    number_width INTEGER,
    number_semantics TEXT NOT NULL DEFAULT 'unknown' CHECK(number_semantics IN ('unknown','asset','serial')),
    is_active INTEGER NOT NULL DEFAULT 1,
    sort_order INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(model_id, display_no)
);

CREATE TABLE IF NOT EXISTS production_batch (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id TEXT NOT NULL UNIQUE,
    batch_no TEXT NOT NULL UNIQUE,
    selection_mode TEXT NOT NULL,
    assembly_stage TEXT CHECK(assembly_stage IN ('旋','傾','尾','組') OR assembly_stage IS NULL),
    work_order_no TEXT,
    product_lot_no TEXT,
    process_name TEXT,
    operator_name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    cancelled_at TEXT,
    cancelled_by TEXT
);

CREATE TABLE IF NOT EXISTS job_run (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_run_id TEXT NOT NULL UNIQUE,
    batch_id TEXT NOT NULL REFERENCES production_batch(batch_id),
    model_id INTEGER NOT NULL REFERENCES model_master(id),
    machine_id INTEGER REFERENCES machine_master(id),
    product_serial TEXT,
    manufacturing_year INTEGER,
    assembly_stage TEXT CHECK(assembly_stage IN ('旋','傾','尾','組') OR assembly_stage IS NULL),
    model_name_snapshot TEXT NOT NULL,
    model_code_snapshot TEXT NOT NULL,
    machine_no_snapshot TEXT,
    number_semantics_snapshot TEXT NOT NULL DEFAULT 'unknown',
    work_order_no TEXT,
    product_lot_no TEXT,
    process_name TEXT,
    planned_qty INTEGER CHECK(planned_qty > 0),
    actual_qty INTEGER,
    status TEXT NOT NULL DEFAULT 'created' CHECK(status IN ('created','started','finished','cancelled')),
    started_at TEXT,
    finished_at TEXT,
    operator_name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS barcode_record (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_run_id TEXT REFERENCES job_run(job_run_id),
    batch_id TEXT REFERENCES production_batch(batch_id),
    barcode_scope TEXT NOT NULL DEFAULT 'job_run' CHECK(barcode_scope IN ('job_run','batch')),
    barcode_type TEXT NOT NULL CHECK(barcode_type IN ('START','FINISH')),
    payload TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    UNIQUE(job_run_id, barcode_type),
    UNIQUE(batch_id, barcode_type)
);

CREATE TABLE IF NOT EXISTS scan_event (
    event_id TEXT PRIMARY KEY,
    payload TEXT,
    barcode_type TEXT,
    job_run_id TEXT,
    result TEXT NOT NULL,
    message TEXT NOT NULL,
    scanned_at TEXT NOT NULL,
    operator_name TEXT
);

CREATE TABLE IF NOT EXISTS audit_log (
    log_id TEXT PRIMARY KEY,
    action TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    entity_id TEXT,
    details TEXT,
    operator_name TEXT,
    created_at TEXT NOT NULL
);

-- A physical completed product.  job_run remains the source for assembly time;
-- this table is the stable hand-off point for production management.
CREATE TABLE IF NOT EXISTS production_machine (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_serial TEXT NOT NULL UNIQUE,
    model_id INTEGER NOT NULL REFERENCES model_master(id),
    model_name_snapshot TEXT NOT NULL,
    model_code_snapshot TEXT NOT NULL,
    completed_at TEXT NOT NULL,
    painted_at TEXT,
    note TEXT,
    center_height_microns INTEGER,
    center_height_measured_at TEXT,
    center_height_measured_by TEXT,
    source_job_run_id TEXT REFERENCES job_run(job_run_id),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS machine_inspection_metric (
    machine_id INTEGER NOT NULL REFERENCES production_machine(id) ON DELETE CASCADE,
    metric_key TEXT NOT NULL,
    value_text TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL,
    PRIMARY KEY (machine_id, metric_key)
);

CREATE TABLE IF NOT EXISTS sales_order (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_no TEXT NOT NULL COLLATE NOCASE UNIQUE,
    notes TEXT,
    customer_name TEXT,
    expected_ship_date TEXT,
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sales_order_line (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL REFERENCES sales_order(id),
    model_id INTEGER NOT NULL REFERENCES model_master(id),
    required_qty INTEGER NOT NULL CHECK(required_qty > 0),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(order_id, model_id)
);

-- Keeping ended rows is the automatic re-assignment history.
CREATE TABLE IF NOT EXISTS machine_assignment (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    machine_id INTEGER NOT NULL REFERENCES production_machine(id),
    order_line_id INTEGER NOT NULL REFERENCES sales_order_line(id),
    assigned_at TEXT NOT NULL,
    unassigned_at TEXT,
    unassigned_reason TEXT,
    assigned_by TEXT NOT NULL
);

-- A verified one-to-one body/tailstock match.  The recorded heights are
-- snapshots so a later measurement correction does not rewrite history.
CREATE TABLE IF NOT EXISTS machine_pairing (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    body_machine_id INTEGER NOT NULL REFERENCES production_machine(id),
    tailstock_machine_id INTEGER NOT NULL REFERENCES production_machine(id),
    body_assignment_id INTEGER NOT NULL REFERENCES machine_assignment(id) ON DELETE CASCADE,
    tailstock_assignment_id INTEGER NOT NULL REFERENCES machine_assignment(id) ON DELETE CASCADE,
    body_center_height_microns INTEGER NOT NULL,
    tailstock_center_height_microns INTEGER NOT NULL,
    height_difference_microns INTEGER NOT NULL,
    paired_at TEXT NOT NULL,
    paired_by TEXT NOT NULL,
    unpaired_at TEXT,
    unpaired_reason TEXT
);

CREATE INDEX IF NOT EXISTS idx_job_run_status ON job_run(status);
CREATE INDEX IF NOT EXISTS idx_job_run_created_at ON job_run(created_at);
CREATE INDEX IF NOT EXISTS idx_job_run_model ON job_run(model_code_snapshot);
CREATE INDEX IF NOT EXISTS idx_job_run_machine ON job_run(machine_no_snapshot);
CREATE INDEX IF NOT EXISTS idx_scan_event_time ON scan_event(scanned_at);
CREATE INDEX IF NOT EXISTS idx_audit_log_time ON audit_log(created_at);
CREATE INDEX IF NOT EXISTS idx_production_machine_model ON production_machine(model_id);
CREATE INDEX IF NOT EXISTS idx_sales_order_line_order ON sales_order_line(order_id);
CREATE INDEX IF NOT EXISTS idx_machine_assignment_line ON machine_assignment(order_line_id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_active_machine_assignment ON machine_assignment(machine_id) WHERE unassigned_at IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_active_body_pairing ON machine_pairing(body_machine_id) WHERE unpaired_at IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_active_tailstock_pairing ON machine_pairing(tailstock_machine_id) WHERE unpaired_at IS NULL;
"""


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(current_app.config["DATABASE"])
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


def close_db(_error=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    db = get_db()
    db.executescript(SCHEMA)
    needs_batch_mode_migration = db.execute("SELECT 1 FROM schema_migrations WHERE version=2").fetchone() is None
    columns = {row["name"] for row in db.execute("PRAGMA table_info(barcode_record)").fetchall()}
    if "batch_id" not in columns:
        db.execute("ALTER TABLE barcode_record RENAME TO barcode_record_v1")
        db.execute("""
            CREATE TABLE barcode_record (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_run_id TEXT REFERENCES job_run(job_run_id),
                batch_id TEXT REFERENCES production_batch(batch_id),
                barcode_scope TEXT NOT NULL DEFAULT 'job_run' CHECK(barcode_scope IN ('job_run','batch')),
                barcode_type TEXT NOT NULL CHECK(barcode_type IN ('START','FINISH')),
                payload TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL,
                UNIQUE(job_run_id, barcode_type),
                UNIQUE(batch_id, barcode_type)
            )
        """)
        db.execute("INSERT INTO barcode_record(id,job_run_id,barcode_type,payload,created_at) SELECT id,job_run_id,barcode_type,payload,created_at FROM barcode_record_v1")
        db.execute("DROP TABLE barcode_record_v1")
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_barcode_batch_type ON barcode_record(batch_id, barcode_type)")
    db.execute("INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)", (1, utc_now()))
    db.execute("INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)", (2, utc_now()))
    db.execute("INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)", (4, utc_now()))
    migrate_product_serials(db)
    migrate_machine_snapshot(db)
    db.execute("INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)", (5, utc_now()))
    migrate_assembly_stage(db)
    db.execute("INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)", (6, utc_now()))
    migrate_job_assembly_stage(db)
    db.execute("INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)", (7, utc_now()))
    migrate_production_management(db)
    db.execute("INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)", (8, utc_now()))
    db.execute("INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)", (9, utc_now()))
    migrate_paint_completion(db)
    db.execute("INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)", (10, utc_now()))
    migrate_sales_order_details(db)
    db.execute("INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)", (11, utc_now()))
    migrate_production_machine_notes(db)
    columns = {row["name"] for row in db.execute("PRAGMA table_info(production_machine)")}
    for column in ("inspection_profile", "import_customer", "import_warranty", "import_sheet"):
        if column not in columns:
            db.execute(f"ALTER TABLE production_machine ADD COLUMN {column} TEXT")
    db.execute("INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)", (12, utc_now()))
    migrate_center_height_pairing(db)
    db.execute("INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)", (13, utc_now()))
    migrate_serial_prefix_casing(db)
    db.execute("INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)", (14, utc_now()))
    migrate_serial_prefix_non_s_casing(db)
    db.execute("INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)", (15, utc_now()))
    ensure_ttj_combined_models(db)
    db.execute("INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)", (16, utc_now()))
    db.execute("""CREATE TABLE IF NOT EXISTS job_pause (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        job_run_id TEXT NOT NULL REFERENCES job_run(job_run_id) ON DELETE CASCADE,
        paused_at TEXT NOT NULL,
        resumed_at TEXT,
        operator_name TEXT NOT NULL
    )""")
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_job_pause_open ON job_pause(job_run_id) WHERE resumed_at IS NULL")
    db.execute("""CREATE TABLE IF NOT EXISTS scan_pause_pending (
        scanner_id TEXT PRIMARY KEY,
        armed_at TEXT NOT NULL
    )""")
    db.execute("INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)", (17, utc_now()))
    if needs_batch_mode_migration:
        db.execute("UPDATE app_settings SET value='batch', updated_at=? WHERE key='batch_scan_mode'", (utc_now(),))
    db.execute(
        "INSERT OR IGNORE INTO app_settings(key, value, updated_at) VALUES (?, ?, ?)",
        ("number_semantics", "unknown", utc_now()),
    )
    db.execute(
        "INSERT OR IGNORE INTO app_settings(key, value, updated_at) VALUES (?, ?, ?)",
        ("batch_scan_mode", "batch", utc_now()),
    )
    db.execute("DELETE FROM app_settings WHERE key IN ('access_password_hash', 'access_password_enabled')")
    db.commit()


def ensure_ttj_combined_models(db):
    """Add selectable combined models while keeping existing records intact."""
    now = utc_now()
    for combined_name, basic_names in TTJ_COMBINED_GROUPS:
        if db.execute("SELECT 1 FROM model_master WHERE model_name=? COLLATE NOCASE", (combined_name,)).fetchone():
            continue
        placeholders = ",".join("?" for _ in basic_names)
        source = db.execute(
            f"SELECT is_active FROM model_master WHERE model_name COLLATE NOCASE IN ({placeholders}) ORDER BY is_active DESC LIMIT 1",
            basic_names,
        ).fetchone()
        if source is None:
            continue
        base_code = "GROUP-" + combined_name
        code = base_code
        suffix = 2
        while db.execute("SELECT 1 FROM model_master WHERE model_code=? COLLATE NOCASE", (code,)).fetchone():
            code = f"{base_code}~{suffix}"
            suffix += 1
        db.execute(
            """INSERT INTO model_master(
                model_name,model_code,serial_prefix,pairing_role,description,is_active,created_at,updated_at
            ) VALUES(?,?,?,'none',?,?,?,?)""",
            (combined_name, code, "L", "共用基本機型", source["is_active"], now, now),
        )


def migrate_production_management(db):
    """Backfill the production-management hand-off from already finished jobs.

    A normal model needs its one finished job. A five-axis product is handed
    over when its combination (組) stage is finished.
    """
    now = utc_now()
    db.execute(
        """
        INSERT OR IGNORE INTO production_machine(
            product_serial,model_id,model_name_snapshot,model_code_snapshot,
            completed_at,source_job_run_id,created_at,updated_at
        )
        SELECT j.product_serial,j.model_id,j.model_name_snapshot,j.model_code_snapshot,
               j.finished_at,j.job_run_id,?,?
        FROM job_run j
        WHERE j.product_serial IS NOT NULL
          AND j.assembly_stage IS NULL
          AND j.status='finished'
        """,
        (now, now),
    )
    db.execute(
        """
        INSERT OR IGNORE INTO production_machine(
            product_serial,model_id,model_name_snapshot,model_code_snapshot,
            completed_at,source_job_run_id,created_at,updated_at
        )
        SELECT j.product_serial,j.model_id,j.model_name_snapshot,j.model_code_snapshot,
               j.finished_at,j.job_run_id,?,?
        FROM job_run j
        WHERE j.product_serial IS NOT NULL
          AND j.assembly_stage='組'
          AND j.status='finished'
        """,
        (now, now),
    )


def migrate_paint_completion(db):
    """Add the production-management hand-off date without rewriting history."""
    columns = {row["name"] for row in db.execute("PRAGMA table_info(production_machine)")}
    if "painted_at" not in columns:
        db.execute("ALTER TABLE production_machine ADD COLUMN painted_at TEXT")


def migrate_production_machine_notes(db):
    """Add an optional on-site reminder for a physical production machine."""
    columns = {row["name"] for row in db.execute("PRAGMA table_info(production_machine)")}
    if "note" not in columns:
        db.execute("ALTER TABLE production_machine ADD COLUMN note TEXT")


def migrate_center_height_pairing(db):
    """Add centre-height capture and model pairing metadata without touching history."""
    model_columns = {row["name"] for row in db.execute("PRAGMA table_info(model_master)").fetchall()}
    if "pairing_role" not in model_columns:
        db.execute("ALTER TABLE model_master ADD COLUMN pairing_role TEXT NOT NULL DEFAULT 'none'")
    if "pairing_group" not in model_columns:
        db.execute("ALTER TABLE model_master ADD COLUMN pairing_group TEXT")

    machine_columns = {row["name"] for row in db.execute("PRAGMA table_info(production_machine)").fetchall()}
    if "center_height_microns" not in machine_columns:
        db.execute("ALTER TABLE production_machine ADD COLUMN center_height_microns INTEGER")
    if "center_height_measured_at" not in machine_columns:
        db.execute("ALTER TABLE production_machine ADD COLUMN center_height_measured_at TEXT")
    if "center_height_measured_by" not in machine_columns:
        db.execute("ALTER TABLE production_machine ADD COLUMN center_height_measured_by TEXT")

    db.execute(
        """
        CREATE TABLE IF NOT EXISTS machine_pairing (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            body_machine_id INTEGER NOT NULL REFERENCES production_machine(id),
            tailstock_machine_id INTEGER NOT NULL REFERENCES production_machine(id),
            body_assignment_id INTEGER NOT NULL REFERENCES machine_assignment(id) ON DELETE CASCADE,
            tailstock_assignment_id INTEGER NOT NULL REFERENCES machine_assignment(id) ON DELETE CASCADE,
            body_center_height_microns INTEGER NOT NULL,
            tailstock_center_height_microns INTEGER NOT NULL,
            height_difference_microns INTEGER NOT NULL,
            paired_at TEXT NOT NULL,
            paired_by TEXT NOT NULL,
            unpaired_at TEXT,
            unpaired_reason TEXT
        )
        """
    )
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_active_body_pairing ON machine_pairing(body_machine_id) WHERE unpaired_at IS NULL")
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_active_tailstock_pairing ON machine_pairing(tailstock_machine_id) WHERE unpaired_at IS NULL")


def migrate_serial_prefix_casing(db):
    """Format only *S master prefixes as Ss/As/Bs while preserving history."""
    if db.execute("SELECT 1 FROM schema_migrations WHERE version=14").fetchone():
        return
    db.execute(
        """
        UPDATE model_master
        SET serial_prefix=UPPER(SUBSTR(serial_prefix, 1, 1)) || 's'
        WHERE LENGTH(serial_prefix)=2 AND UPPER(SUBSTR(serial_prefix, 2, 1))='S'
        """
    )


def migrate_serial_prefix_non_s_casing(db):
    """Restore known non-S prefixes changed by the short-lived version 14 rule."""
    if db.execute("SELECT 1 FROM schema_migrations WHERE version=15").fetchone():
        return
    db.execute("UPDATE model_master SET serial_prefix='ER' WHERE serial_prefix='Er'")
    db.execute("UPDATE model_master SET serial_prefix='CR' WHERE serial_prefix='Cr'")


def migrate_sales_order_details(db):
    """Add the order-header fields used by the production office."""
    columns = {row["name"] for row in db.execute("PRAGMA table_info(sales_order)")}
    if "customer_name" not in columns:
        db.execute("ALTER TABLE sales_order ADD COLUMN customer_name TEXT")
    if "expected_ship_date" not in columns:
        db.execute("ALTER TABLE sales_order ADD COLUMN expected_ship_date TEXT")


def migrate_product_serials(db):
    if db.execute("SELECT 1 FROM schema_migrations WHERE version=3").fetchone():
        # The later five-axis migration permits one serial per assembly stage.
        # Recreating the old serial-only index on startup would reject those
        # legitimate rows before migrate_job_assembly_stage can run.
        if "assembly_stage" not in {row["name"] for row in db.execute("PRAGMA table_info(job_run)")}:
            db.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_job_run_product_serial ON job_run(product_serial) WHERE product_serial IS NOT NULL")
        return

    model_columns = {row["name"] for row in db.execute("PRAGMA table_info(model_master)")}
    if "serial_prefix" not in model_columns:
        db.execute("ALTER TABLE model_master ADD COLUMN serial_prefix TEXT NOT NULL DEFAULT ''")
    prefixes = {"HR255": "E", "RC255": "ER", "AR210": "C", "AR170": "B", "RC210": "CR"}
    for model in db.execute("SELECT id,model_name,model_code FROM model_master").fetchall():
        keys = ["".join(ch for ch in value.upper() if ch.isalnum()) for value in (model["model_code"], model["model_name"]) if value]
        prefix = next((prefixes[key] for key in keys if key in prefixes), None)
        if prefix:
            db.execute("UPDATE model_master SET serial_prefix=? WHERE id=? AND serial_prefix=''", (prefix, model["id"]))

    job_columns = {row["name"] for row in db.execute("PRAGMA table_info(job_run)")}
    machine_id_required = next((row["notnull"] for row in db.execute("PRAGMA table_info(job_run)") if row["name"] == "machine_id"), 0)
    if "product_serial" not in job_columns or "manufacturing_year" not in job_columns or machine_id_required:
        db.commit()
        db.execute("PRAGMA foreign_keys=OFF")
        try:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""
                CREATE TABLE job_run_v3 (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_run_id TEXT NOT NULL UNIQUE,
                    batch_id TEXT NOT NULL REFERENCES production_batch(batch_id),
                    model_id INTEGER NOT NULL REFERENCES model_master(id),
                    machine_id INTEGER REFERENCES machine_master(id),
                    product_serial TEXT,
                    manufacturing_year INTEGER,
                    model_name_snapshot TEXT NOT NULL,
                    model_code_snapshot TEXT NOT NULL,
                    machine_no_snapshot TEXT NOT NULL,
                    number_semantics_snapshot TEXT NOT NULL DEFAULT 'unknown',
                    work_order_no TEXT,
                    product_lot_no TEXT,
                    process_name TEXT,
                    planned_qty INTEGER CHECK(planned_qty > 0),
                    actual_qty INTEGER,
                    status TEXT NOT NULL DEFAULT 'created' CHECK(status IN ('created','started','finished','cancelled')),
                    started_at TEXT,
                    finished_at TEXT,
                    operator_name TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
            """)
            new_columns = ",".join(name for name in ("id", "job_run_id", "batch_id", "model_id", "machine_id", "product_serial", "manufacturing_year", "model_name_snapshot", "model_code_snapshot", "machine_no_snapshot", "number_semantics_snapshot", "work_order_no", "product_lot_no", "process_name", "planned_qty", "actual_qty", "status", "started_at", "finished_at", "operator_name", "created_at", "updated_at") if name in job_columns or name in {"product_serial", "manufacturing_year"})
            select_columns = ",".join(name if name in job_columns else "NULL" for name in new_columns.split(","))
            db.execute(f"INSERT INTO job_run_v3({new_columns}) SELECT {select_columns} FROM job_run")
            db.execute("DROP TABLE job_run")
            db.execute("ALTER TABLE job_run_v3 RENAME TO job_run")
            db.execute("CREATE INDEX idx_job_run_status ON job_run(status)")
            db.execute("CREATE INDEX idx_job_run_created_at ON job_run(created_at)")
            db.execute("CREATE INDEX idx_job_run_model ON job_run(model_code_snapshot)")
            db.execute("CREATE INDEX idx_job_run_machine ON job_run(machine_no_snapshot)")
            db.execute("CREATE UNIQUE INDEX uq_job_run_product_serial ON job_run(product_serial) WHERE product_serial IS NOT NULL")
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.execute("PRAGMA foreign_keys=ON")
    db.execute("INSERT INTO schema_migrations(version,applied_at) VALUES(3,?)", (utc_now(),))
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_job_run_product_serial ON job_run(product_serial) WHERE product_serial IS NOT NULL")


def migrate_machine_snapshot(db):
    """Allow new product records to leave the legacy machine snapshot empty."""
    column = next(row for row in db.execute("PRAGMA table_info(job_run)") if row["name"] == "machine_no_snapshot")
    if not column["notnull"]:
        return

    db.commit()
    db.execute("PRAGMA foreign_keys=OFF")
    try:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""
            CREATE TABLE job_run_v5 (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_run_id TEXT NOT NULL UNIQUE,
                batch_id TEXT NOT NULL REFERENCES production_batch(batch_id),
                model_id INTEGER NOT NULL REFERENCES model_master(id),
                machine_id INTEGER REFERENCES machine_master(id),
                product_serial TEXT,
                manufacturing_year INTEGER,
                model_name_snapshot TEXT NOT NULL,
                model_code_snapshot TEXT NOT NULL,
                machine_no_snapshot TEXT,
                number_semantics_snapshot TEXT NOT NULL DEFAULT 'unknown',
                work_order_no TEXT,
                product_lot_no TEXT,
                process_name TEXT,
                planned_qty INTEGER CHECK(planned_qty > 0),
                actual_qty INTEGER,
                status TEXT NOT NULL DEFAULT 'created' CHECK(status IN ('created','started','finished','cancelled')),
                started_at TEXT,
                finished_at TEXT,
                operator_name TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)
        columns = "id,job_run_id,batch_id,model_id,machine_id,product_serial,manufacturing_year,model_name_snapshot,model_code_snapshot,machine_no_snapshot,number_semantics_snapshot,work_order_no,product_lot_no,process_name,planned_qty,actual_qty,status,started_at,finished_at,operator_name,created_at,updated_at"
        db.execute(f"INSERT INTO job_run_v5({columns}) SELECT {columns} FROM job_run")
        db.execute("DROP TABLE job_run")
        db.execute("ALTER TABLE job_run_v5 RENAME TO job_run")
        db.execute("CREATE INDEX idx_job_run_status ON job_run(status)")
        db.execute("CREATE INDEX idx_job_run_created_at ON job_run(created_at)")
        db.execute("CREATE INDEX idx_job_run_model ON job_run(model_code_snapshot)")
        db.execute("CREATE INDEX idx_job_run_machine ON job_run(machine_no_snapshot)")
        db.execute("CREATE UNIQUE INDEX uq_job_run_product_serial ON job_run(product_serial) WHERE product_serial IS NOT NULL")
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.execute("PRAGMA foreign_keys=ON")


def migrate_assembly_stage(db):
    """Add the optional assembly stage used by new five-axis batches."""
    columns = {row["name"] for row in db.execute("PRAGMA table_info(production_batch)")}
    if "assembly_stage" not in columns:
        db.execute("ALTER TABLE production_batch ADD COLUMN assembly_stage TEXT")


def migrate_job_assembly_stage(db):
    """Allow one product serial to have one job per five-axis stage."""
    columns = {row["name"] for row in db.execute("PRAGMA table_info(job_run)")}
    if "assembly_stage" not in columns:
        db.execute("ALTER TABLE job_run ADD COLUMN assembly_stage TEXT")
    db.execute(
        "UPDATE job_run SET assembly_stage=(SELECT assembly_stage FROM production_batch WHERE production_batch.batch_id=job_run.batch_id) WHERE assembly_stage IS NULL"
    )
    db.execute("DROP INDEX IF EXISTS uq_job_run_product_serial")
    db.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_job_run_product_stage ON job_run(product_serial, assembly_stage) WHERE product_serial IS NOT NULL AND assembly_stage IS NOT NULL"
    )
    db.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_job_run_product_serial_standard ON job_run(product_serial) WHERE product_serial IS NOT NULL AND assembly_stage IS NULL"
    )

