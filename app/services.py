import hashlib
import json
import re
import shutil
import sqlite3
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path


from .db import ensure_ttj_combined_models, get_db, migrate_production_management, utc_now
from .inspection import profile_for_machine, CATEGORIES, PROFILES, SERIES_BY_CATEGORY, SERIES_PROFILE, category_for_model, clean_measurement, editable_fields, profile_for_model, series_for_model
from .ttj import TTJ_SERIES, canonical_ttj_model_name, ttj_series
from .work_calendar import work_seconds


ALLOWED_SEMANTICS = {"unknown", "asset", "serial"}
CODE_RE = re.compile(r"^[^\s|]+$")
STATUS_LABELS = {
    "created": "未完成",
    "started": "未完成",
    "finished": "已完成",
    "cancelled": "已取消",
}
MODEL_SERIAL_PREFIXES = {"HR255": "E", "RC255": "ER", "AR210": "C", "AR170": "B", "RC210": "CR"}
ASSEMBLY_STAGES = ("旋", "傾", "尾", "組")
ASSEMBLY_STAGE_CODES = {"旋": "R", "傾": "T", "尾": "B", "組": "A"}
ASSEMBLY_STAGE_BY_CODE = {code: stage for stage, code in ASSEMBLY_STAGE_CODES.items()}
ASSEMBLY_STAGE_LABELS = {"旋": "旋轉軸", "傾": "傾斜軸", "尾": "尾座", "組": "組合"}
PAIRING_ROLES = ("none", "body", "tailstock")
TAILSTOCK_MODEL_PREFIXES = ("ATTJ-", "HTTJ-", "RT-", "RTA-", "RTH-", "RTH255", "TTJ-")
TTJ_MODEL_PREFIXES = ("ATTJ-", "HTTJ-", "TTJ-")
R_TAILSTOCK_MODEL_PREFIXES = ("RT-", "RTA-", "RTH-", "RTH255")
DEBUG_CLEAR_CHOICES = {
    "production": "報工批次與條碼",
    "scans": "掃描紀錄",
    "workers": "組裝人員",
    "models": "機型與舊機台",
}
TAIPEI_TZ = timezone(timedelta(hours=8), name="Asia/Taipei")


def infer_serial_prefix(model_name, model_code):
    for value in (model_code, model_name):
        key = "".join(char for char in (value or "").upper() if char.isalnum())
        if key in MODEL_SERIAL_PREFIXES:
            return MODEL_SERIAL_PREFIXES[key]
    return ""


def normalize_serial_prefix(value):
    """Only lowercase a trailing S in a two-letter prefix (SS -> Ss)."""
    value = validate_code(value, "製號字首")
    if len(value) == 2 and value.upper().endswith("S"):
        return value[0].upper() + "s"
    return value


def is_five_axis_model(model):
    return (model["model_name"] or "").strip().upper().startswith("F")


def validate_assembly_stage(model, assembly_stage):
    assembly_stage = (assembly_stage or "").strip()
    if is_five_axis_model(model):
        if assembly_stage not in ASSEMBLY_STAGES:
            raise ValueError("五軸機型必須選擇組裝階段：旋轉軸、傾斜軸、尾座或組合")
        return assembly_stage
    if assembly_stage:
        raise ValueError("標準四軸機型不可選擇組裝階段")
    return None


def new_id():
    return str(uuid.uuid4())


def status_label(status):
    return STATUS_LABELS.get(status, status or "-")


def assembly_stage_label(stage):
    """Return a clear report label for a five-axis assembly stage."""
    return ASSEMBLY_STAGE_LABELS.get((stage or "").strip(), "—")


def format_duration(started_at, finished_at, status=None, pauses=()):
    if not started_at:
        return "-"
    if not finished_at and status != "started":
        return "-"
    try:
        seconds = work_seconds(started_at, finished_at or datetime.now(timezone.utc), pauses)
    except (TypeError, ValueError, OverflowError):
        return "-"
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


def job_duration(row):
    pauses = get_db().execute(
        "SELECT paused_at,resumed_at FROM job_pause WHERE job_run_id=?", (row["job_run_id"],)
    ).fetchall()
    return format_duration(row["started_at"], row["finished_at"], row["status"], pauses)


def report_status(row):
    return "已暫停" if row["status"] == "started" and row["is_paused"] else status_label(row["status"])


def format_datetime(value):
    """Format stored UTC timestamps for the Taiwan-based user interface."""
    if not value:
        return "-"
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(TAIPEI_TZ).strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return str(value)


def validate_text(value, field, required=True):
    value = (value or "").strip()
    if required and not value:
        raise ValueError(f"{field}不可為空")
    if "|" in value:
        raise ValueError(f"{field}不可包含 |")
    return value


def validate_code(value, field):
    value = validate_text(value, field)
    if not CODE_RE.match(value):
        raise ValueError(f"{field}格式不正確")
    return value


def add_audit(action, entity_type, entity_id=None, details=None, operator_name=None):
    db = get_db()
    db.execute(
        "INSERT INTO audit_log(log_id, action, entity_type, entity_id, details, operator_name, created_at) VALUES (?,?,?,?,?,?,?)",
        (new_id(), action, entity_type, entity_id, json.dumps(details or {}, ensure_ascii=False), operator_name, utc_now()),
    )


def get_setting(key, default=None):
    row = get_db().execute("SELECT value FROM app_settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(key, value, operator_name="system"):
    if key == "number_semantics" and value not in ALLOWED_SEMANTICS:
        raise ValueError("number_semantics 必須是 unknown、asset 或 serial")
    db = get_db()
    db.execute(
        "INSERT INTO app_settings(key,value,updated_at) VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        (key, value, utc_now()),
    )
    add_audit("update_setting", "app_setting", key, {"value": value}, operator_name)
    db.commit()


def list_models(active_only=False):
    sql = "SELECT * FROM model_master"
    if active_only:
        sql += " WHERE is_active=1"
    return get_db().execute(sql + " ORDER BY sort_order, model_name").fetchall()


def list_selectable_models(active_only=True):
    """Offer combined basic TTJ models but retain detailed variants."""
    models = list_models(active_only)
    available_names = {model["model_name"].upper() for model in models}
    return [
        model for model in models
        if model["model_name"].upper() == canonical_ttj_model_name(model["model_name"]).upper()
        or canonical_ttj_model_name(model["model_name"]).upper() not in available_names
    ]


def compatible_model_ids(model_id):
    """Include old basic IDs and the new combined ID for stock matching."""
    db = get_db()
    model = db.execute("SELECT model_name FROM model_master WHERE id=?", (model_id,)).fetchone()
    if not model:
        return []
    canonical = canonical_ttj_model_name(model["model_name"]).upper()
    if not ttj_series(model["model_name"]):
        return [model_id]
    return [
        row["id"] for row in db.execute("SELECT id,model_name FROM model_master")
        if canonical_ttj_model_name(row["model_name"]).upper() == canonical
    ]


def selectable_model_id(model_id):
    """Store the combined ID for new basic TTJ order lines."""
    db = get_db()
    model = db.execute("SELECT id,model_name FROM model_master WHERE id=?", (model_id,)).fetchone()
    if not model:
        raise ValueError("找不到機型")
    combined_name = canonical_ttj_model_name(model["model_name"])
    if combined_name.upper() == model["model_name"].upper():
        return model["id"]
    combined = db.execute("SELECT id FROM model_master WHERE model_name=? COLLATE NOCASE", (combined_name,)).fetchone()
    return combined["id"] if combined else model["id"]


def list_assembly_workers(active_only=False):
    sql = "SELECT * FROM assembly_worker"
    if active_only:
        sql += " WHERE is_active=1"
    return get_db().execute(sql + " ORDER BY name COLLATE NOCASE").fetchall()


def list_report_operators():
    rows = get_db().execute("""
        SELECT name AS operator_name FROM assembly_worker WHERE trim(name) <> ''
        UNION
        SELECT operator_name FROM job_run WHERE trim(operator_name) <> ''
        ORDER BY operator_name COLLATE NOCASE
    """).fetchall()
    return [row["operator_name"] for row in rows]


def get_assembly_worker(name):
    name = validate_text(name, "組裝人員")
    return get_db().execute(
        "SELECT * FROM assembly_worker WHERE name=? COLLATE NOCASE AND is_active=1",
        (name,),
    ).fetchone()


def create_assembly_worker(name, changed_by="admin"):
    name = validate_text(name, "組裝人員")
    db = get_db()
    now = utc_now()
    try:
        cur = db.execute(
            "INSERT INTO assembly_worker(name,created_at,updated_at) VALUES(?,?,?)",
            (name, now, now),
        )
    except sqlite3.IntegrityError as exc:
        raise ValueError("此組裝人員已存在") from exc
    add_audit("create", "assembly_worker", str(cur.lastrowid), {"name": name}, changed_by)
    db.commit()
    return cur.lastrowid


def set_assembly_worker_active(worker_id, is_active, changed_by="admin"):
    db = get_db()
    worker = db.execute("SELECT name FROM assembly_worker WHERE id=?", (worker_id,)).fetchone()
    if not worker:
        raise ValueError("找不到組裝人員")
    db.execute(
        "UPDATE assembly_worker SET is_active=?,updated_at=? WHERE id=?",
        (int(bool(is_active)), utc_now(), worker_id),
    )
    add_audit("update", "assembly_worker", str(worker_id), {"name": worker["name"], "is_active": bool(is_active)}, changed_by)
    db.commit()


def update_assembly_worker(worker_id, name, changed_by="admin"):
    name = validate_text(name, "組裝人員")
    db = get_db()
    worker = db.execute("SELECT name FROM assembly_worker WHERE id=?", (worker_id,)).fetchone()
    if not worker:
        raise ValueError("找不到組裝人員")
    try:
        db.execute("UPDATE assembly_worker SET name=?,updated_at=? WHERE id=?", (name, utc_now(), worker_id))
    except sqlite3.IntegrityError as exc:
        raise ValueError("此組裝人員已存在") from exc
    add_audit("update", "assembly_worker", str(worker_id), {"old_name": worker["name"], "new_name": name}, changed_by)
    db.commit()


def delete_assembly_worker(worker_id, changed_by="admin"):
    db = get_db()
    worker = db.execute("SELECT name FROM assembly_worker WHERE id=?", (worker_id,)).fetchone()
    if not worker:
        raise ValueError("找不到組裝人員")
    db.execute("DELETE FROM assembly_worker WHERE id=?", (worker_id,))
    add_audit("delete", "assembly_worker", str(worker_id), {"name": worker["name"]}, changed_by)
    db.commit()


def normalize_pairing_role(pairing_role):
    pairing_role = (pairing_role or "none").strip()
    if pairing_role not in PAIRING_ROLES:
        raise ValueError("配對角色不正確")
    return pairing_role


def normalize_pairing_group(pairing_role, pairing_group):
    # Kept only so older forms and historical data remain readable.  New
    # centre-height matching derives the role from the model name instead.
    return (pairing_group or "").strip() or None


def is_tailstock_model(model_name):
    """Return whether a model is a tailstock under the confirmed workflow."""
    return (model_name or "").strip().upper().startswith(TAILSTOCK_MODEL_PREFIXES)


def assembly_model_group(model_name):
    name = (model_name or "").strip().upper()
    if name.startswith(TTJ_MODEL_PREFIXES):
        return "ttj"
    if name.startswith(R_TAILSTOCK_MODEL_PREFIXES):
        return "r"
    return "standard"



def ttj_assembly_size_group(model_name):
    """Group TTJ assembly choices by the shared physical tailstock size."""
    match = re.match(r"^(?:A|H)?TTJ-(\d+)", (model_name or "").strip().upper())
    if not match:
        return "其他尺寸"
    size = int(match.group(1))
    if size in (210, 250, 255):
        return "210／250／255（同一種機台）"
    if size == 320:
        return "320"
    if size >= 400:
        return "400 及以上（400 機台搭配墊高塊）"
    return "其他尺寸（125／170）"


def pairing_role_for_model(model_name):
    return "tailstock" if is_tailstock_model(model_name) else "body"


def create_model(model_name, model_code=None, description="", operator_name="system", serial_prefix=None, pairing_role="none", pairing_group=""):
    model_name = validate_text(model_name, "機型名稱")
    db = get_db()
    existing = db.execute("SELECT model_name,is_active FROM model_master WHERE model_name=? COLLATE NOCASE", (model_name,)).fetchone()
    if existing:
        state = "啟用" if existing["is_active"] else "停用"
        raise ValueError(f"機型名稱已存在：{existing['model_name']}（{state}），請在現有機型中查看或更新")
    if model_code is None:
        # A renamed legacy model can retain its original code. Keep that code
        # intact and allocate a distinct internal code for the new model.
        base_code = validate_code(model_name, "機型名稱")
        model_code = base_code
        suffix = 2
        while db.execute("SELECT 1 FROM model_master WHERE model_code=? COLLATE NOCASE", (model_code,)).fetchone():
            model_code = f"{base_code}~{suffix}"
            suffix += 1
    else:
        model_code = validate_code(model_code, "機型代碼")
    serial_prefix = serial_prefix or infer_serial_prefix(model_name, model_code)
    serial_prefix = normalize_serial_prefix(serial_prefix) if serial_prefix else ""
    pairing_role = normalize_pairing_role(pairing_role)
    pairing_group = normalize_pairing_group(pairing_role, pairing_group)
    now = utc_now()
    try:
        cur = db.execute(
            "INSERT INTO model_master(model_name,model_code,serial_prefix,pairing_role,pairing_group,description,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
            (model_name, model_code, serial_prefix, pairing_role, pairing_group, description.strip(), now, now),
        )
    except sqlite3.IntegrityError as exc:
        raise ValueError("機型代碼已存在") from exc
    ensure_ttj_combined_models(db)
    add_audit("create", "model_master", str(cur.lastrowid), {"model_code": model_code}, operator_name)
    db.commit()
    return cur.lastrowid


def update_model(model_id, model_name, model_code=None, description="", is_active=True, operator_name="system", serial_prefix=None, pairing_role="none", pairing_group=""):
    model_name = validate_text(model_name, "機型名稱")
    db = get_db()
    current = db.execute("SELECT model_code FROM model_master WHERE id=?", (model_id,)).fetchone()
    if not current:
        raise ValueError("找不到機型")
    if db.execute("SELECT 1 FROM model_master WHERE model_name=? COLLATE NOCASE AND id<>?", (model_name, model_id)).fetchone():
        raise ValueError("機型名稱已存在")
    model_code = validate_code(current["model_code"] if model_code is None else model_code, "機型代碼")
    serial_prefix = serial_prefix or infer_serial_prefix(model_name, model_code)
    serial_prefix = normalize_serial_prefix(serial_prefix) if serial_prefix else ""
    pairing_role = normalize_pairing_role(pairing_role)
    pairing_group = normalize_pairing_group(pairing_role, pairing_group)
    try:
        db.execute("UPDATE model_master SET model_name=?,model_code=?,serial_prefix=?,pairing_role=?,pairing_group=?,description=?,is_active=?,updated_at=? WHERE id=?", (model_name, model_code, serial_prefix, pairing_role, pairing_group, description.strip(), int(bool(is_active)), utc_now(), model_id))
    except sqlite3.IntegrityError as exc:
        raise ValueError("機型代碼已存在") from exc
    ensure_ttj_combined_models(db)
    add_audit("update", "model_master", str(model_id), {"model_code": model_code, "pairing_role": pairing_role, "pairing_group": pairing_group, "is_active": bool(is_active)}, operator_name)
    db.commit()


def delete_model(model_id, expected_name, backup_dir, operator_name="admin"):
    db = get_db()

    def check_deletable():
        model = db.execute("SELECT model_name FROM model_master WHERE id=?", (model_id,)).fetchone()
        if not model:
            raise ValueError("找不到機型，可能已經刪除")
        if model["model_name"] != expected_name:
            raise ValueError("機型名稱已變更，請重新整理後再刪除")
        if db.execute("SELECT 1 FROM job_run WHERE model_id=? LIMIT 1", (model_id,)).fetchone():
            raise ValueError("此機型已有報工紀錄，不能刪除；請改用停用")
        if db.execute("SELECT 1 FROM machine_master WHERE model_id=? LIMIT 1", (model_id,)).fetchone():
            raise ValueError("此機型仍有舊機台資料，不能刪除；請改用停用")
        return model

    check_deletable()
    backup = backup_database(backup_dir)
    try:
        db.execute("BEGIN IMMEDIATE")
        model = check_deletable()
        db.execute("DELETE FROM model_master WHERE id=?", (model_id,))
        add_audit("delete", "model_master", str(model_id), {"model_name": model["model_name"], "backup": str(backup)}, operator_name)
        db.commit()
    except sqlite3.IntegrityError as exc:
        db.rollback()
        raise ValueError("此機型仍有關聯資料，不能刪除；請改用停用") from exc
    except Exception:
        db.rollback()
        raise
    return backup


def list_machines(model_id=None, active_only=False):
    clauses, params = [], []
    if model_id:
        clauses.append("model_id=?")
        params.append(model_id)
    if active_only:
        clauses.append("is_active=1")
    sql = "SELECT * FROM machine_master"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    return get_db().execute(sql + " ORDER BY sort_order, number_value, display_no", params).fetchall()


def machine_number_prefix(model_id):
    machines = get_db().execute(
        "SELECT display_no FROM machine_master WHERE model_id=? AND is_active=1 ORDER BY id",
        (model_id,),
    ).fetchall()
    prefixes = set()
    for machine in machines:
        prefix, separator, suffix = machine["display_no"].rpartition("-")
        if not separator or not prefix or not suffix.isdigit():
            return ""
        prefixes.add(prefix + separator)
    return next(iter(prefixes)) if len(prefixes) == 1 else ""


def machine_ids_from_numbers(model_id, machine_numbers):
    tokens = [token.strip() for token in (machine_numbers or "").split(",")]
    if not tokens or any(not token for token in tokens):
        raise ValueError("請以逗號分隔輸入機台編號")
    normalized = [token.casefold() for token in tokens]
    if len(normalized) != len(set(normalized)):
        raise ValueError("機台編號不可重複")

    available = get_db().execute(
        "SELECT id, display_no FROM machine_master WHERE model_id=? AND is_active=1",
        (model_id,),
    ).fetchall()
    machines_by_number = {row["display_no"].casefold(): row["id"] for row in available}
    prefix = machine_number_prefix(model_id)
    machine_numbers = [prefix + token if prefix and token.isdigit() else token for token in tokens]
    invalid = [number for number, token in zip(machine_numbers, tokens) if number.casefold() not in machines_by_number or (prefix and not token.isdigit())]
    if invalid:
        raise ValueError("機台不存在、未啟用或不屬於所選機型：" + ", ".join(invalid))
    return [machines_by_number[number.casefold()] for number in machine_numbers]


def _machine_semantics(value):
    value = value or get_setting("number_semantics", "unknown")
    if value not in ALLOWED_SEMANTICS:
        raise ValueError("編號語意必須是 unknown、asset 或 serial")
    return value


def create_machine(model_id, display_no, number_prefix="", number_value=None, number_width=None, semantics=None, operator_name="system"):
    display_no = validate_code(display_no, "機台編號")
    semantics = _machine_semantics(semantics)
    db = get_db()
    now = utc_now()
    try:
        cur = db.execute(
            "INSERT INTO machine_master(model_id,display_no,number_prefix,number_value,number_width,number_semantics,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
            (model_id, display_no, number_prefix.strip(), number_value, number_width, semantics, now, now),
        )
    except sqlite3.IntegrityError as exc:
        raise ValueError("同一機型的機台編號不可重複") from exc
    add_audit("create", "machine_master", str(cur.lastrowid), {"display_no": display_no, "number_semantics": semantics}, operator_name)
    db.commit()
    return cur.lastrowid


def create_machine_range(model_id, prefix, start, end, width, semantics="unknown", operator_name="system"):
    prefix = validate_code(prefix, "機台前綴")
    semantics = _machine_semantics(semantics)
    if start < 0 or end < start or width < 1:
        raise ValueError("機台範圍或固定寬度不正確")
    db = get_db()
    now = utc_now()
    ids = []
    try:
        for value in range(start, end + 1):
            display_no = f"{prefix}-{value:0{width}d}"
            cur = db.execute("INSERT INTO machine_master(model_id,display_no,number_prefix,number_value,number_width,number_semantics,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)", (model_id, display_no, prefix, value, width, semantics, now, now))
            ids.append(cur.lastrowid)
            add_audit("create", "machine_master", str(cur.lastrowid), {"display_no": display_no, "number_semantics": semantics}, operator_name)
        db.commit()
    except sqlite3.IntegrityError as exc:
        db.rollback()
        raise ValueError("同一機型的機台編號不可重複") from exc
    return ids


def update_machine(machine_id, display_no, semantics, is_active, operator_name="system"):
    display_no = validate_code(display_no, "機台編號")
    semantics = _machine_semantics(semantics)
    db = get_db()
    try:
        db.execute("UPDATE machine_master SET display_no=?,number_semantics=?,is_active=?,updated_at=? WHERE id=?", (display_no, semantics, int(bool(is_active)), utc_now(), machine_id))
    except sqlite3.IntegrityError as exc:
        raise ValueError("同一機型的機台編號不可重複") from exc
    add_audit("update", "machine_master", str(machine_id), {"display_no": display_no, "number_semantics": semantics, "is_active": bool(is_active)}, operator_name)
    db.commit()


def get_batch(batch_id):
    return get_db().execute("SELECT * FROM production_batch WHERE batch_id=?", (batch_id,)).fetchone()


def list_recent_batches(limit=20):
    """Return recent batches with details needed for reprinting."""
    limit = max(1, min(int(limit), 100))
    db = get_db()
    batches = db.execute("SELECT * FROM production_batch ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    recent = []
    for batch in batches:
        jobs = db.execute(
            "SELECT product_serial,machine_no_snapshot,model_name_snapshot FROM job_run WHERE batch_id=? ORDER BY id",
            (batch["batch_id"],),
        ).fetchall()
        serials = [job["product_serial"] or job["machine_no_snapshot"] for job in jobs if job["product_serial"] or job["machine_no_snapshot"]]
        model_names = [job["model_name_snapshot"] for job in jobs if job["model_name_snapshot"]]
        if batch["selection_mode"] == "serial_list":
            serial_range = "、".join(serials)
        elif len(serials) > 1:
            serial_range = f"{serials[0]}~{serials[-1]}"
        else:
            serial_range = serials[0] if serials else "-"
        recent.append(
            {
                "batch_id": batch["batch_id"],
                "created_at": batch["created_at"],
                "model_name": model_names[0] if model_names else "-",
                "assembly_stage": batch["assembly_stage"],
                "serial_range": serial_range,
                "product_count": len(jobs),
                "operator_name": batch["operator_name"],
            }
        )
    return recent


def delete_batch(batch_id, expected_batch_id, confirmation, backup_dir, operator_name="admin"):
    batch_id = validate_text(batch_id, "批次識別碼")
    if batch_id != validate_text(expected_batch_id, "刪除確認"):
        raise ValueError("刪除確認與批次不一致")
    if confirmation != "刪除":
        raise ValueError("請輸入「刪除」確認")

    db = get_db()
    batch = get_batch(batch_id)
    if not batch:
        raise ValueError("找不到報工批次")
    job_ids = [row["job_run_id"] for row in db.execute("SELECT job_run_id FROM job_run WHERE batch_id=?", (batch_id,)).fetchall()]
    barcode_count = db.execute(
        "SELECT COUNT(*) FROM barcode_record WHERE batch_id=? OR job_run_id IN (SELECT job_run_id FROM job_run WHERE batch_id=?)",
        (batch_id, batch_id),
    ).fetchone()[0]
    scan_count = db.execute(
        "SELECT COUNT(*) FROM scan_event WHERE payload IN (SELECT payload FROM barcode_record WHERE batch_id=? OR job_run_id IN (SELECT job_run_id FROM job_run WHERE batch_id=?)) OR job_run_id IN (SELECT job_run_id FROM job_run WHERE batch_id=?)",
        (batch_id, batch_id, batch_id),
    ).fetchone()[0]
    machine_ids = [row["id"] for row in db.execute(
        "SELECT id FROM production_machine WHERE source_job_run_id IN (SELECT job_run_id FROM job_run WHERE batch_id=?)",
        (batch_id,),
    ).fetchall()]
    assignment_count = pairing_count = 0
    if machine_ids:
        placeholders = ",".join("?" for _ in machine_ids)
        assignment_count = db.execute(f"SELECT COUNT(*) FROM machine_assignment WHERE machine_id IN ({placeholders})", machine_ids).fetchone()[0]
        pairing_count = db.execute(
            f"SELECT COUNT(*) FROM machine_pairing WHERE body_machine_id IN ({placeholders}) OR tailstock_machine_id IN ({placeholders})",
            [*machine_ids, *machine_ids],
        ).fetchone()[0]

    # Create a verified snapshot before any DELETE statement.
    backup = backup_database(backup_dir)
    try:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "DELETE FROM scan_event WHERE payload IN (SELECT payload FROM barcode_record WHERE batch_id=? OR job_run_id IN (SELECT job_run_id FROM job_run WHERE batch_id=?)) OR job_run_id IN (SELECT job_run_id FROM job_run WHERE batch_id=?)",
            (batch_id, batch_id, batch_id),
        )
        db.execute("DELETE FROM barcode_record WHERE batch_id=? OR job_run_id IN (SELECT job_run_id FROM job_run WHERE batch_id=?)", (batch_id, batch_id))
        if machine_ids:
            placeholders = ",".join("?" for _ in machine_ids)
            db.execute(
                f"DELETE FROM machine_pairing WHERE body_machine_id IN ({placeholders}) OR tailstock_machine_id IN ({placeholders})",
                [*machine_ids, *machine_ids],
            )
            db.execute(f"DELETE FROM machine_assignment WHERE machine_id IN ({placeholders})", machine_ids)
            db.execute(f"DELETE FROM production_machine WHERE id IN ({placeholders})", machine_ids)
        db.execute("DELETE FROM job_run WHERE batch_id=?", (batch_id,))
        db.execute("DELETE FROM production_batch WHERE batch_id=?", (batch_id,))
        if db.execute("PRAGMA foreign_key_check").fetchall():
            raise ValueError("資料關聯檢查失敗，刪除已取消")
        add_audit(
            "delete",
            "production_batch",
            batch_id,
            {"job_count": len(job_ids), "barcode_count": barcode_count, "scan_count": scan_count, "production_machine_count": len(machine_ids), "assignment_count": assignment_count, "pairing_count": pairing_count, "backup": str(backup)},
            operator_name,
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    return backup, {"job_run": len(job_ids), "barcode_record": barcode_count, "scan_event": scan_count, "production_machine": len(machine_ids), "machine_assignment": assignment_count, "machine_pairing": pairing_count, "production_batch": 1}


def get_job(job_run_id):
    return get_db().execute("SELECT * FROM job_run WHERE job_run_id=?", (job_run_id,)).fetchone()


def sync_production_management():
    """Materialise finished physical machines for the production-management flow."""
    migrate_production_management(get_db())


def confirm_prepainted_batch(batch_id, scanned_at, operator_name):
    """TTJ bodies were painted before assembly; record that fact on FINISH."""
    db = get_db()
    confirmation_date = datetime.fromisoformat(scanned_at).astimezone(TAIPEI_TZ).date().isoformat()
    machines = db.execute(
        """SELECT pm.id,pm.product_serial FROM production_machine pm
           JOIN job_run j ON j.job_run_id=pm.source_job_run_id
           JOIN production_batch b ON b.batch_id=j.batch_id
           WHERE b.batch_id=? AND b.selection_mode='serial_list' AND pm.painted_at IS NULL""",
        (batch_id,),
    ).fetchall()
    for machine in machines:
        db.execute("UPDATE production_machine SET painted_at=?,updated_at=? WHERE id=?", (confirmation_date, scanned_at, machine["id"]))
        add_audit("confirm_prepainted", "production_machine", str(machine["id"]), {"product_serial": machine["product_serial"], "confirmed_on": confirmation_date, "batch_id": batch_id}, operator_name)


def production_inventory(model_id=None):
    """Return production machines by their paint, stock, and assignment state.

    A completed machine waits for paint. Only a painted, unassigned machine
    is usable stock and can be assigned to a requirement sheet.
    """
    db = get_db()
    sync_production_management()
    params = []
    where = ""
    if model_id:
        where = "WHERE pm.model_id=?"
        params.append(model_id)
    summary = db.execute(
        f"""
        SELECT pm.model_id, pm.model_name_snapshot, pm.model_code_snapshot,
               COUNT(*) AS completed_count,
               SUM(CASE WHEN pm.painted_at IS NULL THEN 1 ELSE 0 END) AS pending_paint_count,
               SUM(CASE WHEN pm.painted_at IS NOT NULL AND active_assignment.id IS NULL THEN 1 ELSE 0 END) AS available_count,
               SUM(CASE WHEN pm.painted_at IS NOT NULL AND active_assignment.id IS NOT NULL THEN 1 ELSE 0 END) AS assigned_count,
               SUM(CASE WHEN pm.painted_at IS NOT NULL THEN 1 ELSE 0 END) AS painted_count
        FROM production_machine pm
        LEFT JOIN machine_assignment active_assignment
          ON active_assignment.machine_id=pm.id AND active_assignment.unassigned_at IS NULL
        {where}
        GROUP BY pm.model_id, pm.model_name_snapshot, pm.model_code_snapshot
        ORDER BY pm.model_name_snapshot
        """,
        params,
    ).fetchall()
    machines = db.execute(
        f"""
        SELECT pm.*, j.assembly_stage, j.operator_name AS assembly_worker, active_assignment.id AS assignment_id,
               so.order_no, sol.required_qty,
               (SELECT COUNT(*) FROM machine_assignment assigned
                WHERE assigned.order_line_id=sol.id AND assigned.unassigned_at IS NULL) AS assigned_qty
        FROM production_machine pm
        LEFT JOIN job_run j ON j.job_run_id=pm.source_job_run_id
        LEFT JOIN machine_assignment active_assignment
          ON active_assignment.machine_id=pm.id AND active_assignment.unassigned_at IS NULL
        LEFT JOIN sales_order_line sol ON sol.id=active_assignment.order_line_id
        LEFT JOIN sales_order so ON so.id=sol.order_id
        {where}
        ORDER BY pm.model_name_snapshot, pm.product_serial
        """,
        params,
    ).fetchall()
    return summary, machines


def list_order_lines(active_only=True, model_id=None, order_id=None, unassigned_only=False):
    clauses, params = [], []
    if active_only:
        clauses.append("so.is_active=1")
    if model_id:
        clauses.append("sol.model_id=?")
        params.append(model_id)
    if order_id:
        clauses.append("sol.order_id=?")
        params.append(order_id)
    where = "WHERE " + " AND ".join(clauses) if clauses else ""
    having = "HAVING COUNT(ma.id) < sol.required_qty" if unassigned_only else ""
    rows = get_db().execute(
        f"""
        SELECT sol.*, so.order_no, so.notes, mm.model_name,
               COUNT(ma.id) AS assigned_qty,
               MAX(sol.required_qty-COUNT(ma.id), 0) AS unassigned_qty
        FROM sales_order_line sol
        JOIN sales_order so ON so.id=sol.order_id
        JOIN model_master mm ON mm.id=sol.model_id
        LEFT JOIN machine_assignment ma ON ma.order_line_id=sol.id AND ma.unassigned_at IS NULL
        {where}
        GROUP BY sol.id, so.order_no, so.notes, mm.model_name
        {having}
        ORDER BY so.order_no, mm.model_name
        """,
        params,
    ).fetchall()
    return rows


def list_sales_orders(active_only=True):
    where = "WHERE so.is_active=1" if active_only else ""
    return get_db().execute(
        f"""
        SELECT so.*, COUNT(sol.id) AS line_count,
               COALESCE(SUM(sol.required_qty), 0) AS required_qty,
               COALESCE(SUM((SELECT COUNT(*) FROM machine_assignment ma
                             WHERE ma.order_line_id=sol.id AND ma.unassigned_at IS NULL)), 0) AS assigned_qty
        FROM sales_order so LEFT JOIN sales_order_line sol ON sol.order_id=so.id
        {where}
        GROUP BY so.id ORDER BY so.is_active DESC, so.order_no
        """
    ).fetchall()


def list_order_assignments(order_id):
    rows = get_db().execute(
        """
        SELECT ma.id AS assignment_id, ma.order_line_id, pm.product_serial, pm.painted_at,
               mm.model_name
        FROM machine_assignment ma
        JOIN sales_order_line sol ON sol.id=ma.order_line_id
        JOIN model_master mm ON mm.id=sol.model_id
        JOIN production_machine pm ON pm.id=ma.machine_id
        WHERE sol.order_id=? AND ma.unassigned_at IS NULL
        ORDER BY sol.id, pm.product_serial
        """,
        (order_id,),
    ).fetchall()
    return rows


def get_sales_order(order_id):
    return get_db().execute("SELECT * FROM sales_order WHERE id=?", (order_id,)).fetchone()


def list_available_inventory_machines(model_id):
    sync_production_management()
    model_ids = compatible_model_ids(model_id)
    if not model_ids:
        return []
    placeholders = ",".join("?" for _ in model_ids)
    return get_db().execute(
        f"""
        SELECT pm.*
        FROM production_machine pm
        LEFT JOIN machine_assignment active_assignment
          ON active_assignment.machine_id=pm.id AND active_assignment.unassigned_at IS NULL
        WHERE pm.model_id IN ({placeholders}) AND pm.painted_at IS NOT NULL AND active_assignment.id IS NULL
        ORDER BY pm.painted_at, pm.product_serial
        """,
        model_ids,
    ).fetchall()


def parse_center_height_microns(value):
    """Convert a required three-decimal millimetre measurement to integer microns."""
    raw = str(value or "").strip()
    try:
        height = Decimal(raw)
    except InvalidOperation as exc:
        raise ValueError("中心高度必須是數字，例如 190.002") from exc
    if height <= 0 or height.as_tuple().exponent < -3:
        raise ValueError("中心高度必須為正數，且最多輸入小數點後三位")
    return int(height * 1000)


def list_center_height_machines(query=""):
    """List completed physical machines, with role derived from their model name."""
    sync_production_management()
    params = []
    where = "1=1"
    query = (query or "").strip()
    if query:
        where += " AND pm.product_serial LIKE ? COLLATE NOCASE"
        params.append(f"%{query}%")
    return get_db().execute(
        f"""
        SELECT pm.*, CASE
            WHEN UPPER(pm.model_name_snapshot) LIKE 'ATTJ-%'
              OR UPPER(pm.model_name_snapshot) LIKE 'HTTJ-%'
              OR UPPER(pm.model_name_snapshot) LIKE 'RT-%'
              OR UPPER(pm.model_name_snapshot) LIKE 'RTA-%'
              OR UPPER(pm.model_name_snapshot) LIKE 'RTH-%'
              OR UPPER(pm.model_name_snapshot)='RTH255'
              OR UPPER(pm.model_name_snapshot) LIKE 'TTJ-%'
            THEN 'tailstock' ELSE 'body' END AS pairing_role
        FROM production_machine pm
        WHERE {where}
        ORDER BY CASE WHEN pm.center_height_microns IS NULL THEN 0 ELSE 1 END,
                 pm.painted_at, pm.product_serial
        """,
        params,
    ).fetchall()


def inspection_list_details(machine_ids):
    """Load common order and assembly completion details for the visible page."""
    if not machine_ids:
        return {}
    placeholders = ",".join("?" for _ in machine_ids)
    rows = get_db().execute(
        f"""SELECT pm.id, COALESCE(j.finished_at, NULLIF(pm.completed_at, '')) AS finished_at, COALESCE(so.customer_name, pm.import_customer) AS customer_name, so.order_no
            FROM production_machine pm
            LEFT JOIN job_run j ON j.job_run_id=pm.source_job_run_id
            LEFT JOIN machine_assignment ma ON ma.machine_id=pm.id AND ma.unassigned_at IS NULL
            LEFT JOIN sales_order_line sol ON sol.id=ma.order_line_id
            LEFT JOIN sales_order so ON so.id=sol.order_id
            WHERE pm.id IN ({placeholders})""",
        machine_ids,
    )
    return {
        row["id"]: {
            "customer": row["customer_name"],
            "order": row["order_no"],
            "completed_date": format_datetime(row["finished_at"])[:10] if row["finished_at"] else None,
        }
        for row in rows
    }


def get_center_height_machine_by_serial(product_serial):
    """Look up one physical machine for the inspection screen without mutating it."""
    product_serial = (product_serial or "").strip()
    if not product_serial:
        return None
    return get_db().execute(
        """
        SELECT pm.*, CASE
            WHEN UPPER(pm.model_name_snapshot) LIKE 'ATTJ-%'
              OR UPPER(pm.model_name_snapshot) LIKE 'HTTJ-%'
              OR UPPER(pm.model_name_snapshot) LIKE 'RT-%'
              OR UPPER(pm.model_name_snapshot) LIKE 'RTA-%'
              OR UPPER(pm.model_name_snapshot) LIKE 'RTH-%'
              OR UPPER(pm.model_name_snapshot)='RTH255'
              OR UPPER(pm.model_name_snapshot) LIKE 'TTJ-%'
            THEN 'tailstock' ELSE 'body' END AS pairing_role
        FROM production_machine pm
        WHERE pm.product_serial=? COLLATE NOCASE
        """,
        (product_serial,),
    ).fetchone()


def record_center_height_by_serial(product_serial, center_height, operator_name):
    product_serial = validate_text(product_serial, "機台製號")
    microns = parse_center_height_microns(center_height)
    db = get_db()
    machine = db.execute(
        """
        SELECT pm.* FROM production_machine pm
        WHERE pm.product_serial=? COLLATE NOCASE
        """,
        (product_serial,),
    ).fetchone()
    if not machine:
        raise ValueError("找不到機台製號")
    now = utc_now()
    db.execute(
        "UPDATE production_machine SET center_height_microns=?,center_height_measured_at=?,center_height_measured_by=?,updated_at=? WHERE id=?",
        (microns, now, operator_name or "三次元", now, machine["id"]),
    )
    add_audit("measure_center_height", "production_machine", str(machine["id"]), {"center_height_microns": microns}, operator_name)
    db.commit()
    return machine


def list_inspection_machines(query="", profile=""):
    """Return completed machines with measurements for one column profile."""
    machines = list_center_height_machines(query)
    profiles = {profile_for_machine(m) for m in machines}
    if query and len(profiles) == 1:
        profile = next(iter(profiles))
    elif profile not in PROFILES and profile != "all":
        profile = next((key for key in PROFILES if key in profiles), "standard")
    selected = [dict(m) for m in machines if profile == "all" or profile_for_machine(m) == profile]
    ids = [m["id"] for m in selected]
    values = {}
    latest = {}
    for offset in range(0, len(ids), 500):
        batch = ids[offset:offset + 500]
        placeholders = ",".join("?" for _ in batch)
        for row in get_db().execute(
            f"SELECT machine_id,metric_key,value_text,updated_at,updated_by FROM machine_inspection_metric WHERE machine_id IN ({placeholders})",
            batch,
        ):
            values.setdefault(row["machine_id"], {})[row["metric_key"]] = row["value_text"]
            if row["machine_id"] not in latest or row["updated_at"] > latest[row["machine_id"]][0]:
                latest[row["machine_id"]] = (row["updated_at"], row["updated_by"])
    for machine in selected:
        machine["measurements"] = values.get(machine["id"], {})
        if machine["center_height_microns"] is not None:
            machine["measurements"]["center_height"] = f'{machine["center_height_microns"] / 1000:.3f}'
        metric_at, metric_by = latest.get(machine["id"], (None, None))
        center_at = machine["center_height_measured_at"]
        if center_at and (not metric_at or center_at >= metric_at):
            machine["inspection_at"] = center_at
            machine["inspection_by"] = machine["center_height_measured_by"]
        else:
            machine["inspection_at"] = metric_at
            machine["inspection_by"] = metric_by
    return selected, profile, [key for key in PROFILES if key in profiles] or ["standard"]


def list_categorized_inspection_machines(query="", category="", series="", legacy_profile=""):
    """Select one machine series while retaining its own measurement columns."""
    candidates = list_center_height_machines(query)
    exact_matches = [
        machine for machine in candidates
        if machine["product_serial"].casefold() == (query or "").strip().casefold()
    ] if query else []
    if len(exact_matches) == 1:
        category = category_for_model(exact_matches[0]["model_name_snapshot"])
        series = series_for_model(exact_matches[0]["model_name_snapshot"])
    if not category and not series and legacy_profile:
        legacy_match = next(
            (machine for machine in candidates if profile_for_machine(machine) == legacy_profile),
            None,
        )
        if legacy_match:
            category = category_for_model(legacy_match["model_name_snapshot"])
            series = series_for_model(legacy_match["model_name_snapshot"])
    if category == "all":
        machines, _, _ = list_inspection_machines(query, "all")
        return machines, "all", "all", "all"
    if category not in CATEGORIES:
        category = next(
            (key for key in CATEGORIES if any(category_for_model(machine["model_name_snapshot"]) == key for machine in candidates)),
            "four",
        )
    if series == "all":
        machines, _, _ = list_inspection_machines(query, "all")
        return [m for m in machines if category_for_model(m["model_name_snapshot"]) == category], category, "all", "all"
    if series not in SERIES_BY_CATEGORY[category]:
        series = next(
            (key for key in SERIES_BY_CATEGORY[category] if any(series_for_model(machine["model_name_snapshot"]) == key for machine in candidates)),
            next(iter(SERIES_BY_CATEGORY[category])),
        )
    profile = SERIES_PROFILE[series]
    machines, _, _ = list_inspection_machines(query, profile)
    selected = [
        machine for machine in machines
        if category_for_model(machine["model_name_snapshot"]) == category
        and series_for_model(machine["model_name_snapshot"]) == series
    ]
    return selected, category, series, profile



def get_inspection_machine(machine_id):
    """Load one completed machine with the same values shown in the list."""
    sync_production_management()
    row = get_db().execute(
        "SELECT product_serial,model_name_snapshot FROM production_machine WHERE id=?",
        (machine_id,),
    ).fetchone()
    if row is None:
        return None
    profile = profile_for_machine(row)
    machines, _, _ = list_inspection_machines(row["product_serial"], profile)
    return next((machine for machine in machines if machine["id"] == machine_id), None)


def record_inspection_by_serial(product_serial, measurements, operator_name):
    """Save one completed machine's profile fields, regardless of paint status."""
    product_serial = validate_text(product_serial, "機台製號")
    operator_name = validate_text(operator_name, "量測人員")
    db = get_db()
    machine = db.execute(
        "SELECT * FROM production_machine WHERE product_serial=? COLLATE NOCASE",
        (product_serial,),
    ).fetchone()
    if machine is None:
        raise ValueError("找不到已完成組裝報工的製號")
    profile = profile_for_machine(machine)
    allowed = editable_fields(profile)
    cleaned = {key: clean_measurement(key, measurements.get(key)) for key in allowed}
    now = utc_now()
    before = {
        row["metric_key"]: row["value_text"]
        for row in db.execute("SELECT metric_key,value_text FROM machine_inspection_metric WHERE machine_id=?", (machine["id"],))
    }
    if "center_height" in allowed:
        old_height = machine["center_height_microns"]
        height = cleaned.pop("center_height")
        microns = int(Decimal(height) * 1000) if height is not None else None
        if microns != old_height:
            db.execute(
                "UPDATE production_machine SET center_height_microns=?,center_height_measured_at=?,center_height_measured_by=?,updated_at=? WHERE id=?",
                (microns, now if microns is not None else None, operator_name if microns is not None else None, now, machine["id"]),
            )
    for key, value in cleaned.items():
        if value is None:
            db.execute("DELETE FROM machine_inspection_metric WHERE machine_id=? AND metric_key=?", (machine["id"], key))
        else:
            db.execute(
                """INSERT INTO machine_inspection_metric(machine_id,metric_key,value_text,updated_at,updated_by)
                   VALUES(?,?,?,?,?)
                   ON CONFLICT(machine_id,metric_key) DO UPDATE SET
                   value_text=excluded.value_text,updated_at=excluded.updated_at,updated_by=excluded.updated_by""",
                (machine["id"], key, value, now, operator_name),
            )
    add_audit("measure_inspection", "production_machine", str(machine["id"]), {
        "product_serial": product_serial,
        "before": before,
        "after": cleaned,
        "center_height_before_microns": machine["center_height_microns"],
        "center_height_after_microns": microns if "center_height" in allowed else machine["center_height_microns"],
    }, operator_name)
    db.commit()
    return machine


def get_tailstock_candidates(body_assignment_id):
    db = get_db()
    body = db.execute(
        """
        SELECT ma.id AS body_assignment_id, pm.*, so.id AS order_id, so.order_no
        FROM machine_assignment ma
        JOIN production_machine pm ON pm.id=ma.machine_id
        JOIN sales_order_line sol ON sol.id=ma.order_line_id
        JOIN sales_order so ON so.id=sol.order_id
        LEFT JOIN machine_pairing pairing ON pairing.body_assignment_id=ma.id AND pairing.unpaired_at IS NULL
        WHERE ma.id=? AND ma.unassigned_at IS NULL AND so.is_active=1
          AND pairing.id IS NULL
        """,
        (body_assignment_id,),
    ).fetchone()
    if not body:
        raise ValueError("找不到等待尾座配對的本體")
    if is_tailstock_model(body["model_name_snapshot"]):
        raise ValueError("尾座不能作為中心高配對的本體")
    if body["center_height_microns"] is None:
        raise ValueError("本體尚未輸入中心高度")
    tailstock_line = db.execute(
        """
        SELECT sol.id
        FROM sales_order_line sol
        JOIN model_master tm ON tm.id=sol.model_id
        WHERE sol.order_id=?
          AND (UPPER(tm.model_name) LIKE 'ATTJ-%'
               OR UPPER(tm.model_name) LIKE 'HTTJ-%'
               OR UPPER(tm.model_name) LIKE 'RT-%'
               OR UPPER(tm.model_name) LIKE 'RTA-%'
               OR UPPER(tm.model_name) LIKE 'RTH-%'
               OR UPPER(tm.model_name)='RTH255'
               OR UPPER(tm.model_name) LIKE 'TTJ-%')
          AND (SELECT COUNT(*) FROM machine_assignment used
               WHERE used.order_line_id=sol.id AND used.unassigned_at IS NULL) < sol.required_qty
        LIMIT 1
        """,
        (body["order_id"],),
    ).fetchone()
    if not tailstock_line:
        raise ValueError("此訂單沒有等待配對的相容尾座需求")
    candidate_rows = db.execute(
        """
        SELECT tail.id AS tailstock_machine_id, tail.product_serial, tail.model_name_snapshot,
               tail.center_height_microns, sol.id AS tailstock_order_line_id,
               order_model.model_name AS order_model_name,
               ABS(tail.center_height_microns-?) AS difference_microns
        FROM production_machine tail
        JOIN sales_order_line sol ON sol.order_id=?
        JOIN model_master order_model ON order_model.id=sol.model_id
        LEFT JOIN machine_assignment active_assignment
          ON active_assignment.machine_id=tail.id AND active_assignment.unassigned_at IS NULL
        LEFT JOIN machine_pairing active_pairing
          ON active_pairing.tailstock_machine_id=tail.id AND active_pairing.unpaired_at IS NULL
        WHERE (UPPER(tail.model_name_snapshot) LIKE 'ATTJ-%'
               OR UPPER(tail.model_name_snapshot) LIKE 'HTTJ-%'
               OR UPPER(tail.model_name_snapshot) LIKE 'RT-%'
               OR UPPER(tail.model_name_snapshot) LIKE 'RTA-%'
               OR UPPER(tail.model_name_snapshot) LIKE 'RTH-%'
               OR UPPER(tail.model_name_snapshot)='RTH255'
               OR UPPER(tail.model_name_snapshot) LIKE 'TTJ-%')
          AND tail.painted_at IS NOT NULL AND tail.center_height_microns IS NOT NULL
          AND active_assignment.id IS NULL AND active_pairing.id IS NULL
          AND (SELECT COUNT(*) FROM machine_assignment used
               WHERE used.order_line_id=sol.id AND used.unassigned_at IS NULL) < sol.required_qty
          AND ABS(tail.center_height_microns-?) <= 10
        ORDER BY tail.product_serial, sol.id
        """,
        (body["center_height_microns"], body["order_id"], body["center_height_microns"]),
    ).fetchall()
    candidates = []
    used_tailstocks = set()
    for row in candidate_rows:
        if canonical_ttj_model_name(row["model_name_snapshot"]).upper() != canonical_ttj_model_name(row["order_model_name"]).upper():
            continue
        if row["tailstock_machine_id"] in used_tailstocks:
            continue
        used_tailstocks.add(row["tailstock_machine_id"])
        candidates.append(dict(row))
    return body, candidates


def get_order_tailstock_recommendations(order_id):
    """Return each body in an order that is ready for a manual tailstock choice."""
    recommendations = []
    for body in list_pending_tailstock_pairings(order_id):
        if body["center_height_microns"] is None:
            recommendations.append({"body": body, "candidates": [], "waiting_for_measurement": True})
            continue
        try:
            matched_body, candidates = get_tailstock_candidates(body["body_assignment_id"])
        except ValueError:
            continue
        recommendations.append({"body": matched_body, "candidates": candidates, "waiting_for_measurement": False})
    return recommendations


def list_pending_tailstock_pairings(order_id=None):
    params = []
    order_filter = ""
    if order_id:
        order_filter = " AND so.id=?"
        params.append(order_id)
    return get_db().execute(
        f"""
        SELECT ma.id AS body_assignment_id, pm.product_serial, pm.model_name_snapshot,
               pm.center_height_microns, so.order_no
        FROM machine_assignment ma
        JOIN production_machine pm ON pm.id=ma.machine_id
        JOIN sales_order_line sol ON sol.id=ma.order_line_id
        JOIN sales_order so ON so.id=sol.order_id
        LEFT JOIN machine_pairing pairing ON pairing.body_assignment_id=ma.id AND pairing.unpaired_at IS NULL
        WHERE ma.unassigned_at IS NULL AND so.is_active=1
          AND pairing.id IS NULL
          AND NOT (UPPER(pm.model_name_snapshot) LIKE 'ATTJ-%'
                   OR UPPER(pm.model_name_snapshot) LIKE 'HTTJ-%'
                   OR UPPER(pm.model_name_snapshot) LIKE 'RT-%'
                   OR UPPER(pm.model_name_snapshot) LIKE 'RTA-%'
                   OR UPPER(pm.model_name_snapshot) LIKE 'RTH-%'
                   OR UPPER(pm.model_name_snapshot)='RTH255'
                   OR UPPER(pm.model_name_snapshot) LIKE 'TTJ-%')
          AND EXISTS (
              SELECT 1
              FROM sales_order_line tail_line
              JOIN model_master tail_model ON tail_model.id=tail_line.model_id
              WHERE tail_line.order_id=sol.order_id
                AND (UPPER(tail_model.model_name) LIKE 'ATTJ-%'
                     OR UPPER(tail_model.model_name) LIKE 'HTTJ-%'
                     OR UPPER(tail_model.model_name) LIKE 'RT-%'
                     OR UPPER(tail_model.model_name) LIKE 'RTA-%'
                     OR UPPER(tail_model.model_name) LIKE 'RTH-%'
                     OR UPPER(tail_model.model_name)='RTH255'
                     OR UPPER(tail_model.model_name) LIKE 'TTJ-%')
                AND (SELECT COUNT(*) FROM machine_assignment used
                     WHERE used.order_line_id=tail_line.id AND used.unassigned_at IS NULL) < tail_line.required_qty
          )
        {order_filter}
        ORDER BY pm.center_height_microns IS NULL DESC, so.order_no, pm.product_serial
        """,
        params,
    ).fetchall()


def pair_tailstock(body_assignment_id, tailstock_machine_id, operator_name):
    db = get_db()
    body, candidates = get_tailstock_candidates(body_assignment_id)
    candidate = next((item for item in candidates if item["tailstock_machine_id"] == int(tailstock_machine_id)), None)
    if not candidate:
        raise ValueError("此尾座目前不可配，請重新整理候選清單")
    now = utc_now()
    try:
        db.execute("BEGIN IMMEDIATE")
        cursor = db.execute(
            "INSERT INTO machine_assignment(machine_id,order_line_id,assigned_at,assigned_by) VALUES(?,?,?,?)",
            (candidate["tailstock_machine_id"], candidate["tailstock_order_line_id"], now, operator_name or "admin"),
        )
        tailstock_assignment_id = cursor.lastrowid
        difference = body["center_height_microns"] - candidate["center_height_microns"]
        cursor = db.execute(
            """
            INSERT INTO machine_pairing(
                body_machine_id,tailstock_machine_id,body_assignment_id,tailstock_assignment_id,
                body_center_height_microns,tailstock_center_height_microns,height_difference_microns,
                paired_at,paired_by
            ) VALUES(?,?,?,?,?,?,?,?,?)
            """,
            (body["id"], candidate["tailstock_machine_id"], body_assignment_id, tailstock_assignment_id,
             body["center_height_microns"], candidate["center_height_microns"], difference,
             now, operator_name or "admin"),
        )
        add_audit("pair_tailstock", "machine_pairing", str(cursor.lastrowid), {"body_machine_id": body["id"], "tailstock_machine_id": candidate["tailstock_machine_id"], "difference_microns": difference}, operator_name)
        db.commit()
    except Exception:
        db.rollback()
        raise


def unpair_tailstock(pairing_id, operator_name, reason=""):
    db = get_db()
    pairing = db.execute("SELECT * FROM machine_pairing WHERE id=? AND unpaired_at IS NULL", (pairing_id,)).fetchone()
    if not pairing:
        raise ValueError("找不到有效的本體尾座配對")
    now = utc_now()
    try:
        db.execute("BEGIN IMMEDIATE")
        db.execute("UPDATE machine_pairing SET unpaired_at=?,unpaired_reason=? WHERE id=?", (now, (reason or "").strip() or None, pairing_id))
        db.execute("UPDATE machine_assignment SET unassigned_at=?,unassigned_reason=? WHERE id=? AND unassigned_at IS NULL", (now, "解除本體尾座配對", pairing["tailstock_assignment_id"]))
        add_audit("unpair_tailstock", "machine_pairing", str(pairing_id), {"reason": (reason or "").strip() or None}, operator_name)
        db.commit()
    except Exception:
        db.rollback()
        raise


def create_sales_order(order_no, notes, operator_name, lines=None, customer_name="", expected_ship_date=""):
    order_no = validate_text(order_no, "單號")
    customer_name = validate_text(customer_name, "客戶名稱", required=False) or None
    if expected_ship_date:
        try:
            expected_ship_date = date.fromisoformat(expected_ship_date).isoformat()
        except ValueError as exc:
            raise ValueError("預計出貨日格式不正確") from exc
    else:
        expected_ship_date = None
    now = utc_now()
    db = get_db()
    lines = lines or []
    try:
        cursor = db.execute(
            "INSERT INTO sales_order(order_no,notes,customer_name,expected_ship_date,created_at,updated_at) VALUES(?,?,?,?,?,?)",
            (order_no, (notes or "").strip() or None, customer_name, expected_ship_date, now, now),
        )
        order_id = cursor.lastrowid
        used_models = set()
        for model_id, required_qty in lines:
            try:
                model_id, required_qty = int(model_id), int(required_qty)
            except (TypeError, ValueError) as exc:
                raise ValueError("每個訂單機型都必須填寫正整數台數") from exc
            if required_qty < 1:
                raise ValueError("每個訂單機型都必須填寫正整數台數")
            model_id = selectable_model_id(model_id)
            if model_id in used_models:
                raise ValueError("同一張訂單不可重複填寫相同機型")
            used_models.add(model_id)
            db.execute("INSERT INTO sales_order_line(order_id,model_id,required_qty,created_at,updated_at) VALUES(?,?,?,?,?)", (order_id, model_id, required_qty, now, now))
    except sqlite3.IntegrityError as exc:
        db.rollback()
        raise ValueError("單號已存在") from exc
    except Exception:
        db.rollback()
        raise
    add_audit("create", "sales_order", str(order_id), {"order_no": order_no, "customer_name": customer_name, "expected_ship_date": expected_ship_date, "line_count": len(lines)}, operator_name)
    db.commit()
    return order_id


def update_sales_order(order_id, order_no, customer_name, expected_ship_date, operator_name):
    order_no = validate_text(order_no, "訂單號碼")
    customer_name = validate_text(customer_name, "客戶名稱", required=False) or None
    if expected_ship_date:
        try:
            expected_ship_date = date.fromisoformat(expected_ship_date).isoformat()
        except ValueError as exc:
            raise ValueError("預計出貨日格式不正確") from exc
    else:
        expected_ship_date = None
    db = get_db()
    if not db.execute("SELECT 1 FROM sales_order WHERE id=? AND is_active=1", (order_id,)).fetchone():
        raise ValueError("找不到有效訂單")
    try:
        db.execute(
            "UPDATE sales_order SET order_no=?,customer_name=?,expected_ship_date=?,updated_at=? WHERE id=?",
            (order_no, customer_name, expected_ship_date, utc_now(), order_id),
        )
    except sqlite3.IntegrityError as exc:
        raise ValueError("訂單號碼已存在") from exc
    add_audit("update", "sales_order", str(order_id), {"order_no": order_no, "customer_name": customer_name, "expected_ship_date": expected_ship_date}, operator_name)
    db.commit()


def update_sales_order_line(order_id, line_id, model_id, required_qty, operator_name):
    try:
        model_id, required_qty = int(model_id), int(required_qty)
    except (TypeError, ValueError) as exc:
        raise ValueError("機型與需求台數必須正確填寫") from exc
    if required_qty < 1:
        raise ValueError("訂單需求台數必須是正整數")
    db = get_db()
    line = db.execute(
        "SELECT sol.* FROM sales_order_line sol JOIN sales_order so ON so.id=sol.order_id WHERE sol.id=? AND sol.order_id=? AND so.is_active=1",
        (line_id, order_id),
    ).fetchone()
    if not line:
        raise ValueError("找不到有效訂單機型需求")
    if model_id != line["model_id"]:
        model_id = selectable_model_id(model_id)
    assigned_qty = db.execute("SELECT COUNT(*) FROM machine_assignment WHERE order_line_id=? AND unassigned_at IS NULL", (line_id,)).fetchone()[0]
    if required_qty < assigned_qty:
        raise ValueError(f"此機型已有 {assigned_qty} 台完成配單，需求台數不可低於已配台數")
    if model_id != line["model_id"] and assigned_qty:
        raise ValueError("此機型已有配單；請先取消配單後，才可變更需求機型")
    if model_id != line["model_id"]:
        compatible_ids = compatible_model_ids(model_id)
        placeholders = ",".join("?" for _ in compatible_ids)
        if db.execute(f"SELECT 1 FROM sales_order_line WHERE order_id=? AND model_id IN ({placeholders}) AND id<>?", (order_id, *compatible_ids, line_id)).fetchone():
            raise ValueError("同一張訂單不可重複填寫相同機型")
    db.execute("UPDATE sales_order_line SET model_id=?,required_qty=?,updated_at=? WHERE id=?", (model_id, required_qty, utc_now(), line_id))
    add_audit("update", "sales_order_line", str(line_id), {"order_id": order_id, "model_id": model_id, "required_qty": required_qty}, operator_name)
    db.commit()


def delete_sales_order_line(order_id, line_id, operator_name):
    db = get_db()
    line = db.execute(
        "SELECT sol.* FROM sales_order_line sol JOIN sales_order so ON so.id=sol.order_id WHERE sol.id=? AND sol.order_id=? AND so.is_active=1",
        (line_id, order_id),
    ).fetchone()
    if not line:
        raise ValueError("找不到有效訂單機型需求")
    if db.execute("SELECT 1 FROM machine_assignment WHERE order_line_id=? AND unassigned_at IS NULL", (line_id,)).fetchone():
        raise ValueError("此機型已有配單；請先取消配單後才可移除")
    db.execute("DELETE FROM sales_order_line WHERE id=?", (line_id,))
    add_audit("delete", "sales_order_line", str(line_id), {"order_id": order_id}, operator_name)
    db.commit()


def cancel_sales_order(order_id, operator_name):
    db = get_db()
    order = db.execute("SELECT * FROM sales_order WHERE id=? AND is_active=1", (order_id,)).fetchone()
    if not order:
        raise ValueError("找不到有效訂單")
    now = utc_now()
    assignments = db.execute(
        "SELECT ma.id,ma.machine_id FROM machine_assignment ma JOIN sales_order_line sol ON sol.id=ma.order_line_id WHERE sol.order_id=? AND ma.unassigned_at IS NULL",
        (order_id,),
    ).fetchall()
    try:
        assignment_ids = [assignment["id"] for assignment in assignments]
        if assignment_ids:
            placeholders = ",".join("?" for _ in assignment_ids)
            db.execute(
                f"UPDATE machine_pairing SET unpaired_at=?,unpaired_reason=? WHERE unpaired_at IS NULL AND (body_assignment_id IN ({placeholders}) OR tailstock_assignment_id IN ({placeholders}))",
                (now, "訂單取消", *assignment_ids, *assignment_ids),
            )
        for assignment in assignments:
            db.execute("UPDATE machine_assignment SET unassigned_at=?,unassigned_reason=? WHERE id=?", (now, "訂單取消", assignment["id"]))
            add_audit("unassign", "production_machine", str(assignment["machine_id"]), {"assignment_id": assignment["id"], "reason": "訂單取消"}, operator_name)
        db.execute("UPDATE sales_order SET is_active=0,updated_at=? WHERE id=?", (now, order_id))
        add_audit("cancel", "sales_order", str(order_id), {"order_no": order["order_no"], "released_machine_count": len(assignments)}, operator_name)
        db.commit()
    except Exception:
        db.rollback()
        raise


def delete_sales_order(order_id, operator_name):
    """Permanently remove an order and every assignment record linked to it."""
    db = get_db()
    order = db.execute("SELECT * FROM sales_order WHERE id=? AND is_active=1", (order_id,)).fetchone()
    if not order:
        raise ValueError("找不到有效訂單")
    active_machine_count = db.execute(
        """
        SELECT COUNT(*)
        FROM machine_assignment ma
        JOIN sales_order_line sol ON sol.id=ma.order_line_id
        WHERE sol.order_id=? AND ma.unassigned_at IS NULL
        """,
        (order_id,),
    ).fetchone()[0]
    try:
        # Delete rather than end assignment rows so the removed order has no business history.
        db.execute(
            "DELETE FROM machine_assignment WHERE order_line_id IN (SELECT id FROM sales_order_line WHERE order_id=?)",
            (order_id,),
        )
        db.execute("DELETE FROM sales_order_line WHERE order_id=?", (order_id,))
        db.execute("DELETE FROM sales_order WHERE id=?", (order_id,))
        add_audit("delete", "sales_order", str(order_id), {"order_no": order["order_no"], "released_machine_count": active_machine_count}, operator_name)
        db.commit()
    except Exception:
        db.rollback()
        raise


def add_sales_order_line(order_id, model_id, required_qty, operator_name):
    try:
        required_qty = int(required_qty)
    except (TypeError, ValueError) as exc:
        raise ValueError("訂單需求台數必須是正整數") from exc
    if required_qty < 1:
        raise ValueError("訂單需求台數必須是正整數")
    db = get_db()
    if not db.execute("SELECT 1 FROM sales_order WHERE id=? AND is_active=1", (order_id,)).fetchone():
        raise ValueError("找不到有效訂單")
    model_id = selectable_model_id(model_id)
    compatible_ids = compatible_model_ids(model_id)
    placeholders = ",".join("?" for _ in compatible_ids)
    if db.execute(f"SELECT 1 FROM sales_order_line WHERE order_id=? AND model_id IN ({placeholders})", (order_id, *compatible_ids)).fetchone():
        raise ValueError("同一張訂單的同一機型只能有一筆需求；請改用調整需求功能")
    now = utc_now()
    try:
        cursor = db.execute("INSERT INTO sales_order_line(order_id,model_id,required_qty,created_at,updated_at) VALUES(?,?,?,?,?)", (order_id, model_id, required_qty, now, now))
    except sqlite3.IntegrityError as exc:
        raise ValueError("同一張訂單的同一機型只能有一筆需求；請改用調整需求功能") from exc
    add_audit("create", "sales_order_line", str(cursor.lastrowid), {"order_id": order_id, "model_id": model_id, "required_qty": required_qty}, operator_name)
    db.commit()


def assign_machine(machine_id, order_line_id, operator_name):
    db = get_db()
    machine = db.execute("SELECT * FROM production_machine WHERE id=?", (machine_id,)).fetchone()
    line = db.execute("SELECT sol.*,so.order_no FROM sales_order_line sol JOIN sales_order so ON so.id=sol.order_id WHERE sol.id=? AND so.is_active=1", (order_line_id,)).fetchone()
    if not machine or not line:
        raise ValueError("找不到可配單的機台或有效訂單明細")
    if machine["model_id"] not in compatible_model_ids(line["model_id"]):
        raise ValueError("製號機型與訂單需求機型不一致")
    if is_tailstock_model(machine["model_name_snapshot"]):
        raise ValueError("尾座必須由訂單頁的中心高推薦完成配單")
    if not machine["painted_at"]:
        raise ValueError("\u8acb\u5148\u767b\u8a18\u5674\u6f06\u5b8c\u6210\u5165\u5eab\uff0c\u624d\u53ef\u914d\u55ae")
    if db.execute("SELECT 1 FROM machine_assignment WHERE machine_id=? AND unassigned_at IS NULL", (machine_id,)).fetchone():
        raise ValueError("此製號已有有效配單，請先解除或改配")
    assigned_qty = db.execute(
        "SELECT COUNT(*) FROM machine_assignment WHERE order_line_id=? AND unassigned_at IS NULL",
        (order_line_id,),
    ).fetchone()[0]
    if assigned_qty >= line["required_qty"]:
        raise ValueError("\u6b64\u9700\u6c42\u55ae\u660e\u7d30\u5df2\u5b8c\u6210\u914d\u55ae\uff0c\u4e0d\u53ef\u8d85\u984d\u914d\u7f6e")
    now = utc_now()
    cursor = db.execute("INSERT INTO machine_assignment(machine_id,order_line_id,assigned_at,assigned_by) VALUES(?,?,?,?)", (machine_id, order_line_id, now, operator_name or "admin"))
    add_audit("assign", "production_machine", str(machine_id), {"order_line_id": order_line_id, "order_no": line["order_no"]}, operator_name)
    db.commit()
    return cursor.lastrowid


def assign_machines(machine_ids, order_line_id, operator_name):
    """Assign a selected set of available machines to one order line atomically."""
    try:
        machine_ids = [int(machine_id) for machine_id in machine_ids]
    except (TypeError, ValueError) as exc:
        raise ValueError("請選擇有效的庫存機台") from exc
    if not machine_ids:
        raise ValueError("請至少選擇一台機台")
    if len(set(machine_ids)) != len(machine_ids):
        raise ValueError("機台不可重複選擇")

    db = get_db()
    line = db.execute(
        "SELECT sol.*,so.order_no FROM sales_order_line sol JOIN sales_order so ON so.id=sol.order_id WHERE sol.id=? AND so.is_active=1",
        (order_line_id,),
    ).fetchone()
    if not line:
        raise ValueError("找不到有效訂單明細")
    assigned_qty = db.execute(
        "SELECT COUNT(*) FROM machine_assignment WHERE order_line_id=? AND unassigned_at IS NULL",
        (order_line_id,),
    ).fetchone()[0]
    if assigned_qty + len(machine_ids) > line["required_qty"]:
        raise ValueError(f"此需求單明細尚缺 {line['required_qty'] - assigned_qty} 台，不能超額配單")

    placeholders = ",".join("?" for _ in machine_ids)
    machines = db.execute(
        f"""
        SELECT pm.*, active_assignment.id AS assignment_id
        FROM production_machine pm
        LEFT JOIN machine_assignment active_assignment
          ON active_assignment.machine_id=pm.id AND active_assignment.unassigned_at IS NULL
        WHERE pm.id IN ({placeholders})
        """,
        machine_ids,
    ).fetchall()
    if len(machines) != len(machine_ids):
        raise ValueError("部分機台不存在")
    for machine in machines:
        if machine["model_id"] not in compatible_model_ids(line["model_id"]):
            raise ValueError("選取的機台與訂單需求機型不一致")
        if is_tailstock_model(machine["model_name_snapshot"]):
            raise ValueError("尾座必須由訂單頁的中心高推薦完成配單")
        if not machine["painted_at"]:
            raise ValueError("選取的機台尚未登記噴漆完成入庫")
        if machine["assignment_id"]:
            raise ValueError("選取的機台已有有效配單，請重新整理後再試")

    now = utc_now()
    try:
        for machine_id in machine_ids:
            cursor = db.execute(
                "INSERT INTO machine_assignment(machine_id,order_line_id,assigned_at,assigned_by) VALUES(?,?,?,?)",
                (machine_id, order_line_id, now, operator_name or "admin"),
            )
            add_audit(
                "assign",
                "production_machine",
                str(machine_id),
                {"order_line_id": order_line_id, "order_no": line["order_no"]},
                operator_name,
            )
        db.commit()
    except Exception:
        db.rollback()
        raise
    return len(machine_ids)


def unassign_machine(assignment_id, operator_name, reason=""):
    db = get_db()
    assignment = db.execute("SELECT * FROM machine_assignment WHERE id=? AND unassigned_at IS NULL", (assignment_id,)).fetchone()
    if not assignment:
        raise ValueError("找不到有效配單")
    now = utc_now()
    try:
        _release_pairing_for_assignment(db, assignment_id, now, reason or "解除配單", operator_name)
        db.execute("UPDATE machine_assignment SET unassigned_at=?,unassigned_reason=? WHERE id=?", (now, (reason or "").strip() or None, assignment_id))
        add_audit("unassign", "production_machine", str(assignment["machine_id"]), {"assignment_id": assignment_id, "reason": (reason or "").strip() or None}, operator_name)
        db.commit()
    except Exception:
        db.rollback()
        raise


def _release_pairing_for_assignment(db, assignment_id, now, reason, operator_name):
    """Close a pairing whenever either assignment is changed outside its page."""
    pairing = db.execute(
        "SELECT * FROM machine_pairing WHERE unpaired_at IS NULL AND (body_assignment_id=? OR tailstock_assignment_id=?)",
        (assignment_id, assignment_id),
    ).fetchone()
    if not pairing:
        return
    db.execute("UPDATE machine_pairing SET unpaired_at=?,unpaired_reason=? WHERE id=?", (now, reason, pairing["id"]))
    if pairing["body_assignment_id"] == assignment_id:
        db.execute(
            "UPDATE machine_assignment SET unassigned_at=?,unassigned_reason=? WHERE id=? AND unassigned_at IS NULL",
            (now, "本體解除配單，尾座自動退回", pairing["tailstock_assignment_id"]),
        )
    add_audit("unpair_tailstock", "machine_pairing", str(pairing["id"]), {"reason": reason}, operator_name)


def mark_machine_painted(machine_id, painted_at, operator_name):
    try:
        painted_at = date.fromisoformat((painted_at or "").strip()).isoformat()
    except ValueError as exc:
        raise ValueError("噴漆完成日格式不正確") from exc
    db = get_db()
    machine = db.execute("SELECT * FROM production_machine WHERE id=?", (machine_id,)).fetchone()
    if not machine:
        raise ValueError("找不到機台")
    if machine["painted_at"]:
        raise ValueError("此機台已登記噴漆完成")
    db.execute("UPDATE production_machine SET painted_at=?,updated_at=? WHERE id=?", (painted_at, utc_now(), machine_id))
    add_audit("paint_complete", "production_machine", str(machine_id), {"painted_at": painted_at}, operator_name)
    db.commit()


def mark_machines_painted(machine_ids, painted_at, operator_name):
    try:
        machine_ids = list(dict.fromkeys(int(machine_id) for machine_id in machine_ids))
        painted_at = date.fromisoformat((painted_at or "").strip()).isoformat()
    except (TypeError, ValueError) as exc:
        raise ValueError("請選擇機台並確認噴漆完成日期") from exc
    if not machine_ids:
        raise ValueError("請至少勾選一台機台")
    db = get_db()
    placeholders = ",".join("?" for _ in machine_ids)
    machines = db.execute(
        f"SELECT id,product_serial,painted_at FROM production_machine WHERE id IN ({placeholders})",
        machine_ids,
    ).fetchall()
    if len(machines) != len(machine_ids) or any(machine["painted_at"] for machine in machines):
        raise ValueError("部分機台已入庫或不存在，請重新整理清單")
    now = utc_now()
    try:
        for machine in machines:
            db.execute("UPDATE production_machine SET painted_at=?,updated_at=? WHERE id=?", (painted_at, now, machine["id"]))
            add_audit("paint_complete", "production_machine", str(machine["id"]), {"painted_at": painted_at}, operator_name)
        db.commit()
    except Exception:
        db.rollback()
        raise
    return [machine["product_serial"] for machine in machines]


def mark_machine_painted_by_serial(product_serial, painted_at, operator_name):
    """Register paint completion from the serial number recorded on site."""
    product_serial = validate_text(product_serial, "機台號碼")
    sync_production_management()
    machine = get_db().execute(
        "SELECT * FROM production_machine WHERE product_serial=? COLLATE NOCASE",
        (product_serial,),
    ).fetchone()
    if not machine:
        raise ValueError("找不到已完成組裝的機台號碼，請先確認機台號碼與組裝完成狀態")
    mark_machine_painted(machine["id"], painted_at, operator_name)
    return machine


def update_production_machine_note(machine_id, note, operator_name):
    """Store an optional reminder without changing a machine's stock eligibility."""
    note = validate_text(note, "機台備註", required=False) or None
    db = get_db()
    machine = db.execute("SELECT id FROM production_machine WHERE id=?", (machine_id,)).fetchone()
    if not machine:
        raise ValueError("找不到機台")
    db.execute("UPDATE production_machine SET note=?,updated_at=? WHERE id=?", (note, utc_now(), machine_id))
    add_audit("update_note", "production_machine", str(machine_id), {"note": note}, operator_name)
    db.commit()


def reassign_machine(assignment_id, new_order_line_id, operator_name, reason="改配"):
    db = get_db()
    assignment = db.execute("SELECT * FROM machine_assignment WHERE id=? AND unassigned_at IS NULL", (assignment_id,)).fetchone()
    if not assignment:
        raise ValueError("找不到有效配單")
    machine_id = assignment["machine_id"]
    machine = db.execute("SELECT model_id FROM production_machine WHERE id=?", (machine_id,)).fetchone()
    line = db.execute("SELECT sol.*,so.order_no FROM sales_order_line sol JOIN sales_order so ON so.id=sol.order_id WHERE sol.id=? AND so.is_active=1", (new_order_line_id,)).fetchone()
    if not line:
        raise ValueError("找不到有效訂單明細")
    if machine["model_id"] not in compatible_model_ids(line["model_id"]):
        raise ValueError("製號機型與訂單需求機型不一致")
    assigned_qty = db.execute(
        "SELECT COUNT(*) FROM machine_assignment WHERE order_line_id=? AND unassigned_at IS NULL",
        (new_order_line_id,),
    ).fetchone()[0]
    if new_order_line_id != assignment["order_line_id"] and assigned_qty >= line["required_qty"]:
        raise ValueError("\u6b64\u9700\u6c42\u55ae\u660e\u7d30\u5df2\u5b8c\u6210\u914d\u55ae\uff0c\u4e0d\u53ef\u8d85\u984d\u914d\u7f6e")
    # Finish the prior assignment and create the new one in one transaction.
    now = utc_now()
    try:
        _release_pairing_for_assignment(db, assignment_id, now, reason or "改配", operator_name)
        db.execute("UPDATE machine_assignment SET unassigned_at=?,unassigned_reason=? WHERE id=?", (now, (reason or "改配").strip(), assignment_id))
        cursor = db.execute("INSERT INTO machine_assignment(machine_id,order_line_id,assigned_at,assigned_by) VALUES(?,?,?,?)", (machine_id, new_order_line_id, now, operator_name or "admin"))
        add_audit("reassign", "production_machine", str(machine_id), {"old_assignment_id": assignment_id, "new_assignment_id": cursor.lastrowid, "new_order_line_id": new_order_line_id, "order_no": line["order_no"]}, operator_name)
        db.commit()
    except Exception:
        db.rollback()
        raise


def create_batch(model_id, manufacturing_year, starting_number, product_count, operator_name, assembly_stage=None):
    try:
        manufacturing_year = int(manufacturing_year)
        starting_number = int(starting_number)
        product_count = int(product_count)
    except (TypeError, ValueError) as exc:
        raise ValueError("製作年份、起始流水號與台數都必須是正整數") from exc
    if not 2010 <= manufacturing_year <= 2108 or starting_number < 1 or product_count < 1:
        raise ValueError("製作年份需為 2010–2108，起始流水號與台數必須是正整數")
    operator_name = validate_text(operator_name, "組裝人員")
    db = get_db()
    model = db.execute("SELECT * FROM model_master WHERE id=? AND is_active=1", (model_id,)).fetchone()
    if not model:
        raise ValueError("機型不存在或已停用")
    assembly_stage = validate_assembly_stage(model, assembly_stage)
    serial_prefix = model["serial_prefix"] or infer_serial_prefix(model["model_name"], model["model_code"])
    if not serial_prefix:
        raise ValueError("此機型尚未設定製號字首，請至機型主檔設定")
    year_marker = f"{manufacturing_year - 2009:02d}"
    serials = [f"{serial_prefix}{year_marker}-{number:02d}" for number in range(starting_number, starting_number + product_count)]
    placeholders = ",".join("?" for _ in serials)
    if assembly_stage:
        used = db.execute(
            f"SELECT product_serial FROM job_run WHERE product_serial IN ({placeholders}) AND assembly_stage=?",
            [*serials, assembly_stage],
        ).fetchall()
    else:
        used = db.execute(
            f"SELECT product_serial FROM job_run WHERE product_serial IN ({placeholders}) AND assembly_stage IS NULL",
            serials,
        ).fetchall()
    legacy_used = db.execute(f"SELECT machine_no_snapshot FROM job_run WHERE machine_no_snapshot IN ({placeholders})", serials).fetchall()
    if used or legacy_used:
        duplicates = {row[0] for row in [*used, *legacy_used]}
        raise ValueError("以下製號已存在，請更換起始流水號：" + ", ".join(sorted(duplicates)))
    now = utc_now()
    batch_id = new_id()
    batch_no = "B-" + datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S") + "-" + batch_id[:6].upper()
    db.execute("INSERT INTO production_batch(batch_id,batch_no,selection_mode,assembly_stage,operator_name,created_at) VALUES(?,?,?,?,?,?)", (batch_id, batch_no, "serial_range", assembly_stage, operator_name, now))
    job_ids = []
    for serial in serials:
        job_id = new_id()
        job_ids.append(job_id)
        db.execute("INSERT INTO job_run(job_run_id,batch_id,model_id,machine_id,product_serial,manufacturing_year,assembly_stage,model_name_snapshot,model_code_snapshot,machine_no_snapshot,number_semantics_snapshot,planned_qty,status,operator_name,created_at,updated_at) VALUES(?,?,?,NULL,?,?,?,?,?,NULL,'unknown',NULL,'created',?,?,?)", (job_id, batch_id, model_id, serial, manufacturing_year, assembly_stage, model["model_name"], model["model_code"], operator_name, now, now))
    add_audit("create", "production_batch", batch_id, {"job_count": len(job_ids), "manufacturing_year": manufacturing_year, "assembly_stage": assembly_stage, "serials": serials}, operator_name)
    db.commit()
    return batch_id, job_ids


def create_serial_list_batch(model_id, serial_text, operator_name):
    """Create one TTJ-family assembly batch from painted bodies with known serials."""
    operator_name = validate_text(operator_name, "組裝人員")
    db = get_db()
    model = db.execute("SELECT * FROM model_master WHERE id=? AND is_active=1", (model_id,)).fetchone()
    if not model or assembly_model_group(model["model_name"]) != "ttj":
        raise ValueError("請選擇有效的 TTJ 系列機型")
    entries = [(number, line.strip().upper()) for number, line in enumerate((serial_text or "").splitlines(), 1) if line.strip()]
    if not entries:
        raise ValueError("請至少填入一格完整製號")
    if len(entries) > 30:
        raise ValueError("每批最多輸入 30 台尾座製號")
    serials = []
    seen = set()
    for line_number, serial in entries:
        if not CODE_RE.fullmatch(serial):
            raise ValueError(f"第 {line_number} 格製號格式不正確，請輸入完整製號且不要包含空白")
        if serial in seen:
            raise ValueError(f"第 {line_number} 格製號重複：{serial}")
        seen.add(serial)
        serials.append(serial)
    placeholders = ",".join("?" for _ in serials)
    existing = db.execute(
        f"SELECT product_serial FROM job_run WHERE product_serial COLLATE NOCASE IN ({placeholders}) UNION SELECT product_serial FROM production_machine WHERE product_serial COLLATE NOCASE IN ({placeholders}) UNION SELECT machine_no_snapshot FROM job_run WHERE machine_no_snapshot COLLATE NOCASE IN ({placeholders})",
        [*serials, *serials, *serials],
    ).fetchall()
    if existing:
        raise ValueError("以下製號已存在：" + "、".join(sorted(row[0] for row in existing)))
    now = utc_now()
    batch_id = new_id()
    batch_no = "B-" + datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S") + "-" + batch_id[:6].upper()
    try:
        db.execute("INSERT INTO production_batch(batch_id,batch_no,selection_mode,assembly_stage,operator_name,created_at) VALUES(?,?,?,?,?,?)", (batch_id, batch_no, "serial_list", None, operator_name, now))
        job_ids = []
        for serial in serials:
            job_id = new_id()
            job_ids.append(job_id)
            db.execute("INSERT INTO job_run(job_run_id,batch_id,model_id,machine_id,product_serial,manufacturing_year,assembly_stage,model_name_snapshot,model_code_snapshot,machine_no_snapshot,number_semantics_snapshot,planned_qty,status,operator_name,created_at,updated_at) VALUES(?,?,?,NULL,?,NULL,NULL,?,?,NULL,'unknown',NULL,'created',?,?,?)", (job_id, batch_id, model_id, serial, model["model_name"], model["model_code"], operator_name, now, now))
        add_audit("create", "production_batch", batch_id, {"job_count": len(job_ids), "serials": serials, "selection_mode": "serial_list"}, operator_name)
        db.commit()
    except sqlite3.IntegrityError as exc:
        db.rollback()
        raise ValueError("製號已存在，請重新確認本批輸入") from exc
    return batch_id, job_ids


def checksum_for(parts):
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:8].upper()


def compact_batch_token(batch_id):
    return batch_id.replace("-", "").upper()[:8]


def make_payload(kind, job):
    parts = ["INTJR", "V1", kind, job["batch_id"], job["job_run_id"], job["model_code_snapshot"], job["machine_no_snapshot"]]
    return "|".join(parts + [checksum_for(parts)])


def make_batch_payload(kind, batch, jobs):
    if batch["assembly_stage"]:
        prefix = "I2" + ("S" if kind == "START" else "F")
        token = compact_batch_token(batch["batch_id"])
        stage_code = ASSEMBLY_STAGE_CODES[batch["assembly_stage"]]
        return prefix + token + stage_code + checksum_for([prefix, token, stage_code])[:4]
    prefix = "I1" + ("S" if kind == "START" else "F")
    token = compact_batch_token(batch["batch_id"])
    return prefix + token + checksum_for([prefix, token])[:4]


def parse_payload(payload):
    raw = (payload or "").strip()
    if len(raw) == 16 and raw[:2] == "I2" and raw[2] in {"S", "F"}:
        prefix, token, stage_code, check = raw[:3], raw[3:11], raw[11], raw[12:]
        if stage_code not in ASSEMBLY_STAGE_BY_CODE or checksum_for([prefix, token, stage_code])[:4] != check:
            raise ValueError("條碼 checksum 或組裝階段不正確")
        return {"system": "INTJR", "version": "2", "type": "START" if raw[2] == "S" else "FINISH", "batch_token": token, "assembly_stage": ASSEMBLY_STAGE_BY_CODE[stage_code], "checksum": check, "scope": "batch"}
    if len(raw) == 15 and raw[:2] == "I1" and raw[2] in {"S", "F"}:
        prefix, token, check = raw[:3], raw[3:11], raw[11:]
        if checksum_for([prefix, token])[:4] != check:
            raise ValueError("條碼 checksum 不正確")
        return {"system": "INTJR", "version": "1", "type": "START" if raw[2] == "S" else "FINISH", "batch_token": token, "checksum": check, "scope": "batch"}
    parts = raw.split("|")
    if len(parts) == 5 and parts[0] == "INTJR" and parts[1] in {"1", "V1"}:
        if parts[2] not in {"S", "F", "START", "FINISH"} or checksum_for(parts[:-1]) != parts[-1]:
            raise ValueError("條碼 checksum 或類型不正確")
        return {"system": parts[0], "version": parts[1], "type": {"S": "START", "F": "FINISH"}.get(parts[2], parts[2]), "batch_token": parts[3], "checksum": parts[4], "scope": "batch"}
    if len(parts) != 8 or parts[0] != "INTJR":
        raise ValueError("無效條碼格式")
    if parts[1] != "V1":
        raise ValueError("不支援的條碼版本")
    if parts[2] not in {"START", "FINISH"}:
        raise ValueError("不支援的條碼類型")
    if checksum_for(parts[:-1]) != parts[-1]:
        raise ValueError("條碼 checksum 不正確")
    return {"system": parts[0], "version": parts[1], "type": parts[2], "batch_id": parts[3], "job_run_id": parts[4], "model_code": parts[5], "machine_no": parts[6], "checksum": parts[7], "scope": "job_run"}


def ensure_barcodes(batch_id):
    db = get_db()
    jobs = db.execute("SELECT * FROM job_run WHERE batch_id=? ORDER BY id", (batch_id,)).fetchall()
    now = utc_now()
    batch = get_batch(batch_id)
    if batch["selection_mode"] in {"serial_range", "serial_list"} or get_setting("batch_scan_mode", "batch") == "batch":
        for kind in ("START", "FINISH"):
            payload = make_batch_payload(kind, batch, jobs)
            db.execute("INSERT OR IGNORE INTO barcode_record(batch_id,barcode_scope,barcode_type,payload,created_at) VALUES(?,?,?,?,?)", (batch_id, "batch", kind, payload, now))
    else:
        for job in jobs:
            for kind in ("START", "FINISH"):
                payload = make_payload(kind, job)
                db.execute("INSERT OR IGNORE INTO barcode_record(job_run_id,barcode_scope,barcode_type,payload,created_at) VALUES(?,?,?,?,?)", (job["job_run_id"], "job_run", kind, payload, now))
    db.commit()
    return jobs


def complete_batch_for_test(batch_id, operator_name="測試略過條碼"):
    """Complete a brand-new batch through the normal scan path for local testing."""
    db = get_db()
    batch = get_batch(batch_id)
    if not batch:
        raise ValueError("找不到報工批次")
    jobs = ensure_barcodes(batch_id)
    if not jobs or any(job["status"] != "created" for job in jobs):
        raise ValueError("僅能略過尚未開始的測試批次")
    records = db.execute(
        """
        SELECT * FROM barcode_record
        WHERE batch_id=? OR job_run_id IN (SELECT job_run_id FROM job_run WHERE batch_id=?)
        ORDER BY barcode_scope, job_run_id, CASE barcode_type WHEN 'START' THEN 0 ELSE 1 END
        """,
        (batch_id, batch_id),
    ).fetchall()
    batch_records = [record for record in records if record["barcode_scope"] == "batch"]
    if batch_records:
        start = next(record for record in batch_records if record["barcode_type"] == "START")
        finish = next(record for record in batch_records if record["barcode_type"] == "FINISH")
        results = [scan(start["payload"], operator_name), scan(finish["payload"], operator_name)]
    else:
        starts = [record for record in records if record["barcode_type"] == "START"]
        finishes = [record for record in records if record["barcode_type"] == "FINISH"]
        results = [scan(record["payload"], operator_name) for record in starts]
        results.extend(scan(record["payload"], operator_name) for record in finishes)
    if any(result["result"] != "success" for result in results):
        raise ValueError("測試略過條碼失敗，請查看掃描紀錄")
    add_audit("test_complete_batch", "production_batch", batch_id, {"job_count": len(jobs)}, operator_name)
    db.commit()
    return len(jobs)


PAUSE_BARCODE = "I0PAUSE"
PAUSE_ARM_SECONDS = 30


def apply_pause_scan(db, jobs, kind, scanner_id, scanned_at, operator_name):
    """Handle an armed pause or resume. Return None for a normal scan."""
    pending = db.execute("SELECT armed_at FROM scan_pause_pending WHERE scanner_id=?", (scanner_id,)).fetchone()
    if pending:
        db.execute("DELETE FROM scan_pause_pending WHERE scanner_id=?", (scanner_id,))
        age = (datetime.fromisoformat(scanned_at) - datetime.fromisoformat(pending["armed_at"])).total_seconds()
        if 0 <= age <= PAUSE_ARM_SECONDS:
            if not all(job["status"] == "started" for job in jobs):
                return "invalid", "只有進行中的報工可以暫停"
            ids = [job["job_run_id"] for job in jobs]
            if any(db.execute("SELECT 1 FROM job_pause WHERE job_run_id=? AND resumed_at IS NULL", (job_id,)).fetchone() for job_id in ids):
                return "duplicate", "此報工已暫停"
            db.executemany("INSERT INTO job_pause(job_run_id,paused_at,operator_name) VALUES(?,?,?)",
                           [(job_id, scanned_at, operator_name) for job_id in ids])
            return "success", f"已暫停 {len(ids)} 筆報工"
        return "invalid", "暫停操作已逾時，請重新掃描暫停條碼"
    open_ids = [job["job_run_id"] for job in jobs if job["status"] == "started" and
                db.execute("SELECT 1 FROM job_pause WHERE job_run_id=? AND resumed_at IS NULL", (job["job_run_id"],)).fetchone()]
    if open_ids and kind == "START":
        db.executemany("UPDATE job_pause SET resumed_at=? WHERE job_run_id=? AND resumed_at IS NULL",
                       [(scanned_at, job_id) for job_id in open_ids])
        return "success", f"已恢復 {len(open_ids)} 筆報工"
    if open_ids and kind == "FINISH" and not any(job["status"] == "created" for job in jobs):
        db.executemany("UPDATE job_pause SET resumed_at=? WHERE job_run_id=? AND resumed_at IS NULL",
                       [(scanned_at, job_id) for job_id in open_ids])
    return None


def scan(payload, operator_name="scanner", scanner_id=None):
    db = get_db()
    if not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")
    scanner_id = scanner_id or operator_name
    event_id = new_id()
    scanned_at = utc_now()
    if (payload or "").strip() == PAUSE_BARCODE:
        pending = db.execute("SELECT armed_at FROM scan_pause_pending WHERE scanner_id=?", (scanner_id,)).fetchone()
        if pending and 0 <= (datetime.fromisoformat(scanned_at) - datetime.fromisoformat(pending["armed_at"])).total_seconds() <= PAUSE_ARM_SECONDS:
            result, message = "duplicate", "已選擇暫停，請掃描原本的開始或結束條碼"
        else:
            db.execute("INSERT OR REPLACE INTO scan_pause_pending(scanner_id,armed_at) VALUES(?,?)", (scanner_id, scanned_at))
            result, message = "success", f"請在 {PAUSE_ARM_SECONDS} 秒內掃描原本的開始或結束條碼以暫停"
        db.execute("INSERT INTO scan_event(event_id,payload,barcode_type,result,message,scanned_at,operator_name) VALUES(?,?,?,?,?,?,?)",
                   (event_id, payload, "PAUSE", result, message, scanned_at, operator_name))
        db.commit()
        return {"event_id": event_id, "result": result, "message": message, "scanned_at": scanned_at}
    try:
        parsed = parse_payload(payload)
        kind = parsed["type"]
        if parsed.get("scope") == "batch":
            candidates = db.execute("SELECT * FROM production_batch WHERE upper(replace(batch_id, '-', '')) LIKE ?", (parsed["batch_token"] + "%",)).fetchall()
            if len(candidates) != 1:
                raise ValueError("找不到相符的報工批次")
            batch_id = candidates[0]["batch_id"]
            if parsed.get("assembly_stage") and candidates[0]["assembly_stage"] != parsed["assembly_stage"]:
                raise ValueError("條碼組裝階段與報工批次不一致")
            jobs = db.execute("SELECT * FROM job_run WHERE batch_id=? ORDER BY id", (batch_id,)).fetchall()
            if not jobs:
                raise ValueError("找不到相符的報工批次")
            pause_result = apply_pause_scan(db, jobs, kind, scanner_id, scanned_at, operator_name)
            if pause_result:
                result, message = pause_result
            elif kind == "START":
                pending = [job for job in jobs if job["status"] == "created"]
                if pending:
                    db.executemany("UPDATE job_run SET status='started',started_at=?,updated_at=? WHERE job_run_id=?", [(scanned_at, scanned_at, job["job_run_id"]) for job in pending])
                    result, message = "success", f"整批 START 成功：{len(pending)} 台產品"
                elif all(job["status"] == "started" for job in jobs):
                    result, message = "duplicate", "此批次已完成 START"
                else:
                    result, message = "invalid", "此批次已完成或已取消"
            else:
                started = [job for job in jobs if job["status"] == "started"]
                created = [job for job in jobs if job["status"] == "created"]
                if created:
                    result, message = "invalid", "批次內仍有產品未 START，不能 FINISH"
                elif started:
                    db.executemany("UPDATE job_run SET status='finished',actual_qty=CASE WHEN product_serial IS NULL THEN planned_qty ELSE actual_qty END,finished_at=?,updated_at=? WHERE job_run_id=?", [(scanned_at, scanned_at, job["job_run_id"]) for job in started])
                    result, message = "success", f"整批 FINISH 成功：{len(started)} 台產品"
                elif all(job["status"] == "finished" for job in jobs):
                    result, message = "duplicate", "此批次已完成 FINISH"
                else:
                    result, message = "invalid", "此批次已取消或沒有可完成的產品"
            db.execute("INSERT INTO scan_event(event_id,payload,barcode_type,job_run_id,result,message,scanned_at,operator_name) VALUES(?,?,?,?,?,?,?,?)", (event_id, payload, kind, None, result, message, scanned_at, operator_name))
            if result == "success" and kind == "FINISH" and not pause_result:
                sync_production_management()
                if candidates[0]["selection_mode"] == "serial_list":
                    confirm_prepainted_batch(batch_id, scanned_at, operator_name)
            db.commit()
            return {"event_id": event_id, "result": result, "message": message, "scanned_at": scanned_at}

        job = get_job(parsed["job_run_id"])
        if not job or job["batch_id"] != parsed["batch_id"] or job["model_code_snapshot"] != parsed["model_code"] or job["machine_no_snapshot"] != parsed["machine_no"]:
            raise ValueError("找不到相符的報工資料")
        pause_result = apply_pause_scan(db, [job], kind, scanner_id, scanned_at, operator_name)
        if pause_result:
            result, message = pause_result
        elif kind == "START":
            if job["status"] == "created":
                db.execute("UPDATE job_run SET status='started',started_at=?,updated_at=? WHERE job_run_id=?", (scanned_at, scanned_at, job["job_run_id"]))
                result, message = "success", f"START 成功：{job['machine_no_snapshot']}"
            elif job["status"] == "started":
                result, message = "duplicate", f"已於 {format_datetime(job['started_at'])} START"
            else:
                result, message = "invalid", "此報工已完成或已取消"
        else:
            if job["status"] == "started":
                db.execute("UPDATE job_run SET status='finished',actual_qty=CASE WHEN product_serial IS NULL THEN planned_qty ELSE actual_qty END,finished_at=?,updated_at=? WHERE job_run_id=?", (scanned_at, scanned_at, job["job_run_id"]))
                result, message = "success", f"FINISH 成功：{job['machine_no_snapshot']}"
            elif job["status"] == "created":
                result, message = "invalid", "必須先掃描 START"
            elif job["status"] == "finished":
                result, message = "duplicate", f"已於 {format_datetime(job['finished_at'])} 完成"
            else:
                result, message = "invalid", "此報工已取消"
        db.execute("INSERT INTO scan_event(event_id,payload,barcode_type,job_run_id,result,message,scanned_at,operator_name) VALUES(?,?,?,?,?,?,?,?)", (event_id, payload, kind, job["job_run_id"], result, message, scanned_at, operator_name))
    except ValueError as exc:
        result, message = "invalid", str(exc)
        db.execute("INSERT INTO scan_event(event_id,payload,result,message,scanned_at,operator_name) VALUES(?,?,?,?,?,?)", (event_id, payload, result, message, scanned_at, operator_name))
    if result == "success" and kind == "FINISH" and not pause_result:
        sync_production_management()
    db.commit()
    return {"event_id": event_id, "result": result, "message": message, "scanned_at": scanned_at}


def correct_actual_qty(job_run_id, actual_qty, operator_name):
    try:
        actual_qty = int(actual_qty)
    except (TypeError, ValueError) as exc:
        raise ValueError("完成量必須是非負整數") from exc
    if actual_qty < 0:
        raise ValueError("完成量必須是非負整數")
    db = get_db()
    job = get_job(job_run_id)
    if not job:
        raise ValueError("找不到報工")
    if job["status"] != "finished":
        raise ValueError("只有已完成報工可更正完成量")
    old_qty = job["actual_qty"]
    db.execute("UPDATE job_run SET actual_qty=?,updated_at=? WHERE job_run_id=?", (actual_qty, utc_now(), job_run_id))
    add_audit("correct_actual_qty", "job_run", job_run_id, {"old_actual_qty": old_qty, "new_actual_qty": actual_qty}, operator_name)
    db.commit()


def query_report(filters):
    db = get_db()
    clauses, params = [], []
    status_group = (filters.get("status_group") or "").strip()
    if status_group == "incomplete":
        clauses.append("j.status IN ('created','started')")
    elif status_group == "paused":
        clauses.append("j.status='started' AND EXISTS(SELECT 1 FROM job_pause p WHERE p.job_run_id=j.job_run_id AND p.resumed_at IS NULL)")
    elif status_group == "finished":
        clauses.append("j.status='finished'")
    elif status_group == "cancelled":
        clauses.append("j.status='cancelled'")
    mapping = {"model_name": "j.model_name_snapshot", "model_code": "j.model_code_snapshot", "machine_no": "COALESCE(j.product_serial,j.machine_no_snapshot)", "status": "j.status"}
    for key, column in mapping.items():
        value = (filters.get(key) or "").strip()
        if value:
            clauses.append(f"{column} LIKE ?")
            params.append(f"%{value}%")
    operator_name = (filters.get("operator_name") or "").strip()
    if operator_name:
        clauses.append("j.operator_name = ?")
        params.append(operator_name)
    for key, op in (("date_from", ">="), ("date_to", "<=")):
        value = (filters.get(key) or "").strip()
        if value:
            clauses.append(f"substr(j.created_at,1,10) {op} ?")
            params.append(value)
    sql = "SELECT j.*, EXISTS(SELECT 1 FROM job_pause p WHERE p.job_run_id=j.job_run_id AND p.resumed_at IS NULL) AS is_paused FROM job_run j"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    return db.execute(sql + " ORDER BY j.created_at DESC, j.id DESC", params).fetchall()


def summarize_report_by_operator(rows):
    """Summarize the currently filtered report rows by assembly worker."""
    summaries = {}
    for row in rows:
        operator_name = (row["operator_name"] or "").strip() or "未指定"
        summary = summaries.setdefault(
            operator_name,
            {
                "operator_name": operator_name,
                "assembly_quantity": 0,
                "finished": 0,
                "started": 0,
                "paused": 0,
                "created": 0,
                "cancelled": 0,
            },
        )
        status = "paused" if row["status"] == "started" and row["is_paused"] else row["status"]
        if status in summary:
            summary[status] += 1
        if status != "cancelled":
            summary["assembly_quantity"] += 1

    result = []
    for summary in summaries.values():
        quantity = summary["assembly_quantity"]
        summary["completion_rate"] = round(summary["finished"] * 100 / quantity, 1) if quantity else 0.0
        result.append(summary)
    return sorted(result, key=lambda item: (-item["assembly_quantity"], item["operator_name"].casefold()))


def export_xlsx(rows, path):
    from copy import copy
    from openpyxl import Workbook
    from openpyxl.utils import get_column_letter

    headers = ["機型", "製號", "組裝階段", "狀態", "開始時間", "結束時間", "時長", "組裝人員"]
    wb = Workbook()
    ws = wb.active
    ws.title = "明細"
    ws.append(headers)
    def excel_value(value):
        if not isinstance(value, str):
            return value
        return "'" + value if value[:1] in {"=", "+", "-", "@"} else value

    for row in rows:
        values = [row["model_name_snapshot"], row["product_serial"] or row["machine_no_snapshot"], assembly_stage_label(row["assembly_stage"]), report_status(row), format_datetime(row["started_at"]), format_datetime(row["finished_at"]), job_duration(row), row["operator_name"]]
        ws.append([excel_value(v) for v in values])
    for cell in ws[1]:
        header_font = copy(cell.font)
        header_font.bold = True
        cell.font = header_font
    for idx, header in enumerate(headers, 1):
        ws.column_dimensions[get_column_letter(idx)].width = min(max(len(header) + 2, 12), 24)

    stats = wb.create_sheet("員工統計")
    stats_headers = ["組裝人員", "組裝數量", "已完成", "進行中", "暫停", "未開始", "已取消", "完成率"]
    stats.append(stats_headers)
    for summary in summarize_report_by_operator(rows):
        stats.append(
            [
                excel_value(summary["operator_name"]),
                summary["assembly_quantity"],
                summary["finished"],
                summary["started"],
                summary["paused"],
                summary["created"],
                summary["cancelled"],
                summary["completion_rate"] / 100,
            ]
        )
    for cell in stats[1]:
        header_font = copy(cell.font)
        header_font.bold = True
        cell.font = header_font
    for cell in stats["H"][1:]:
        cell.number_format = "0.0%"
    for idx, header in enumerate(stats_headers, 1):
        stats.column_dimensions[get_column_letter(idx)].width = min(max(len(header) + 4, 12), 24)

    wb.save(path)


def backup_database(target_dir):
    db = get_db()
    target_dir = Path(target_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
    target = target_dir / f"intjr_backup_{timestamp}.db"
    check = sqlite3.connect(target)
    try:
        db.backup(check)
        integrity = check.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        check.close()
    if integrity != "ok" or target.stat().st_size <= 0:
        raise ValueError("備份驗證失敗")
    add_audit("backup", "database", str(target), {"integrity": integrity})
    db.commit()
    return target


def debug_clear_counts():
    db = get_db()
    tables = ("production_batch", "job_run", "barcode_record", "scan_event", "assembly_worker", "model_master", "machine_master")
    return {table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in tables}


def clear_debug_data(selected, confirmation, backup_dir, operator_name="admin"):
    selected = set(selected)
    if not selected or selected - DEBUG_CLEAR_CHOICES.keys():
        raise ValueError("請選擇有效的清除項目")
    if confirmation != "清除":
        raise ValueError("請輸入「清除」確認")

    db = get_db()
    counts = debug_clear_counts()
    if "production" not in selected and counts["job_run"] and selected & {"workers", "models"}:
        raise ValueError("仍有報工資料；若要清除主檔，請同時選擇報工批次與條碼")

    # A verified SQLite snapshot is created before any DELETE statement.
    backup = backup_database(backup_dir)
    removed = {}
    try:
        db.execute("BEGIN IMMEDIATE")
        if selected & {"production", "scans"}:
            db.execute("DELETE FROM scan_event")
            removed["scan_event"] = counts["scan_event"]
        if "production" in selected:
            for table in ("barcode_record", "job_run", "production_batch"):
                db.execute(f"DELETE FROM {table}")
                removed[table] = counts[table]
        if "workers" in selected:
            db.execute("DELETE FROM assembly_worker")
            removed["assembly_worker"] = counts["assembly_worker"]
        if "models" in selected:
            for table in ("machine_master", "model_master"):
                db.execute(f"DELETE FROM {table}")
                removed[table] = counts[table]
        if db.execute("PRAGMA foreign_key_check").fetchall():
            raise ValueError("資料關聯檢查失敗，清除已取消")
        add_audit("debug_clear", "database", details={"selected": sorted(selected), "removed": removed, "backup": str(backup)}, operator_name=operator_name)
        db.commit()
    except Exception:
        db.rollback()
        raise
    return backup, removed


def verify_sqlite_backup(path):
    path = Path(path)
    if not path.is_file() or path.stat().st_size <= 0:
        raise ValueError("備份檔不存在或為空檔")
    check = sqlite3.connect(path)
    try:
        integrity = check.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        check.close()
    if integrity != "ok":
        raise ValueError("備份檔 integrity_check 失敗")
    return path


def restore_database(source_path, target_path, backup_dir, operator_name="admin"):
    source_path = verify_sqlite_backup(source_path)
    safety_backup = backup_database(backup_dir)
    target_path = Path(target_path)
    temp_target = target_path.with_suffix(target_path.suffix + ".restore.tmp")
    shutil.copy2(source_path, temp_target)
    verify_sqlite_backup(temp_target)
    shutil.copy2(temp_target, target_path)
    temp_target.unlink(missing_ok=True)
    add_audit("restore", "database", str(target_path), {"source": str(source_path), "safety_backup": str(safety_backup)}, operator_name)
    get_db().commit()
    return safety_backup

