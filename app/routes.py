import tempfile
import json
import hmac
import secrets
import sqlite3
import re
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path

from flask import Blueprint, abort, current_app, flash, jsonify, redirect, render_template, request, send_file, session, url_for

from .barcode import code128_svg
from .db import get_db
from .services import inspection_list_details, selectable_model_id
from .inspection import profile_for_machine, CALIBRATION_FIELDS, CATEGORIES, FIELDS, PROFILES, SERIES_OPTIONS_BY_CATEGORY, category_for_model, editable_fields, profile_for_model, series_for_model
from .inspection_export import available_inspection_years, export_inspection_workbook
from .inspection_export_layout import SOURCE_LAYOUTS
from .services import ASSEMBLY_STAGES, DEBUG_CLEAR_CHOICES, add_sales_order_line, assembly_model_group, assign_machine, assign_machines, backup_database, cancel_sales_order, clear_debug_data, complete_batch_for_test, correct_actual_qty, create_assembly_worker, create_batch, create_model, create_sales_order, create_serial_list_batch, debug_clear_counts, delete_assembly_worker, delete_batch, delete_model, delete_sales_order_line, delete_sales_order, ensure_barcodes, export_xlsx, get_assembly_worker, get_batch, get_center_height_machine_by_serial, get_inspection_machine, get_job, get_order_tailstock_recommendations, get_sales_order, get_tailstock_candidates, is_five_axis_model, list_assembly_workers, list_available_inventory_machines, list_categorized_inspection_machines, list_center_height_machines, list_models, list_selectable_models, list_order_assignments, list_order_lines, list_pending_tailstock_pairings, list_recent_batches, list_report_operators, list_sales_orders, mark_machine_painted, mark_machine_painted_by_serial, mark_machines_painted, pair_tailstock, parse_payload, production_inventory, query_report, record_center_height_by_serial, record_inspection_by_serial, list_inspection_machines, reassign_machine, restore_database, scan, set_assembly_worker_active, summarize_report_by_operator, unassign_machine, unpair_tailstock, update_assembly_worker, update_model, update_production_machine_note, update_sales_order, update_sales_order_line
from .ttj import TTJ_SERIES, ttj_series

bp = Blueprint("main", __name__)

WORKFLOW_ENDPOINTS = {
    "main.assignment_home", "main.production_management", "main.completed_assignments",
    "main.orders", "main.order_new", "main.order_create_legacy", "main.order_line_create",
    "main.order_edit", "main.order_update", "main.order_line_update", "main.order_line_delete",
    "main.order_cancel", "main.order_delete", "main.order_assignment", "main.order_line_assign",
    "main.order_tailstock_pair", "main.machine_assign", "main.machine_unassign",
    "main.machine_reassign", "main.machine_paint_complete", "main.machine_paint_complete_by_serial",
    "main.machine_paint_complete_selected", "main.production_machine_note", "main.center_height", "main.center_height_machine", "main.center_height_sheet", "main.center_height_sheet_save", "main.center_height_history", "main.center_height_export",
    "main.tailstock_pairing", "main.tailstock_pairing_create", "main.tailstock_pairing_cancel",
}


def safe_next_path(value):
    return value if value and value.startswith("/") and not value.startswith("//") else url_for("main.index")


@bp.before_request
def require_workflow_unlock():
    if request.endpoint not in WORKFLOW_ENDPOINTS or session.get("workflow_unlocked"):
        return None
    return redirect(url_for("main.workflow_unlock", next=request.full_path.rstrip("?")))


def render_home(scan_result=None):
    stats = get_db().execute(
        """
        SELECT
            COALESCE(SUM(CASE WHEN status IN ('created','started') THEN 1 ELSE 0 END), 0) AS incomplete,
            COALESCE(SUM(CASE WHEN status='finished' THEN 1 ELSE 0 END), 0) AS finished,
            COALESCE(SUM(CASE WHEN status='cancelled' THEN 1 ELSE 0 END), 0) AS cancelled
        FROM job_run
        """
    ).fetchone()
    cards = [
        {"label": "未完成", "count": stats["incomplete"], "filter": "incomplete"},
        {"label": "已完成", "count": stats["finished"], "filter": "finished"},
        {"label": "已取消", "count": stats["cancelled"], "filter": "cancelled"},
    ]
    return render_template("index.html", stats=cards, scan_result=scan_result)


@bp.route("/", methods=["GET", "POST"])
def index():
    if request.method == "GET":
        session.pop("workflow_unlocked", None)
    return render_template("system_home.html")


@bp.get("/assembly")
def assembly_home():
    return render_home()


@bp.get("/assembly/overview")
def assembly_overview():
    return render_home()


@bp.get("/jobs/type")
def job_type_selector():
    return render_template("assembly_selector.html")


@bp.route("/workflow/unlock", methods=["GET", "POST"])
def workflow_unlock():
    next_path = safe_next_path(request.form.get("next") if request.method == "POST" else request.args.get("next"))
    if request.method == "POST":
        password = request.form.get("password", "")
        if password and hmac.compare_digest(password, current_app.config["WORKFLOW_ACCESS_PASSWORD"]):
            session["workflow_unlocked"] = True
            return redirect(next_path)
        flash("密碼錯誤，請重新輸入", "error")
    return render_template("workflow_unlock.html", next_path=next_path)


@bp.route("/models", methods=["GET", "POST"])
def models():
    if request.method == "POST":
        try:
            create_model(request.form.get("model_name"), description=request.form.get("description", ""), operator_name=request.form.get("operator_name", "admin"), serial_prefix=request.form.get("serial_prefix"), pairing_role=request.form.get("pairing_role"), pairing_group=request.form.get("pairing_group"))
            flash("機型已建立", "success")
        except ValueError as exc:
            flash(str(exc), "error")
    token = session.get("model_delete_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["model_delete_token"] = token
    return render_template("models.html", models=list_models(), delete_token=token)


@bp.post("/models/<int:model_id>/update")
def model_update(model_id):
    try:
        update_model(model_id, request.form.get("model_name"), description=request.form.get("description", ""), is_active=request.form.get("is_active") == "1", operator_name=request.form.get("operator_name", "admin"), serial_prefix=request.form.get("serial_prefix"), pairing_role=request.form.get("pairing_role"), pairing_group=request.form.get("pairing_group"))
        flash("機型已更新", "success")
    except ValueError as exc:
        flash(str(exc), "error")
    return redirect(url_for("main.models"))


@bp.post("/models/<int:model_id>/delete")
def model_delete(model_id):
    token = session.get("model_delete_token", "")
    if not token or not hmac.compare_digest(token, request.form.get("csrf_token", "")):
        flash("刪除確認已失效，請重新開啟機型主檔", "error")
        return redirect(url_for("main.models"))
    try:
        backup = delete_model(model_id, request.form.get("expected_name", ""), current_app.config["BACKUP_DIRECTORY"])
        session.pop("model_delete_token", None)
        flash(f"機型已刪除；資料庫備份：{backup.name}", "success")
    except (ValueError, OSError, sqlite3.Error) as exc:
        flash(f"沒有刪除機型：{exc}", "error")
    return redirect(url_for("main.models"))


@bp.route("/machines", methods=["GET", "POST"])
def machines():
    flash("新產品報工不需要先建立機台主檔，請直接從建立報工輸入機型、年份、起始流水號與台數。", "info")
    return redirect(url_for("main.job_new"))


@bp.post("/machines/<int:machine_id>/update")
def machine_update(machine_id):
    flash("新流程不再維護機台主檔；舊機台資料僅保留供歷史資料相容。", "info")
    return redirect(url_for("main.job_new"))


@bp.route("/assembly-workers", methods=["GET", "POST"])
def assembly_workers():
    if request.method == "POST":
        try:
            create_assembly_worker(request.form.get("name"), request.form.get("changed_by", "admin"))
            flash("組裝人員已新增", "success")
        except ValueError as exc:
            flash(str(exc), "error")
    return render_template("assembly_workers.html", workers=list_assembly_workers())


@bp.post("/assembly-workers/<int:worker_id>/status")
def assembly_worker_status(worker_id):
    try:
        set_assembly_worker_active(worker_id, request.form.get("is_active") == "1", request.form.get("changed_by", "admin"))
        flash("組裝人員狀態已更新", "success")
    except ValueError as exc:
        flash(str(exc), "error")
    return redirect(url_for("main.assembly_workers"))


@bp.post("/assembly-workers/<int:worker_id>/update")
def assembly_worker_update(worker_id):
    try:
        update_assembly_worker(worker_id, request.form.get("name"), request.form.get("changed_by", "admin"))
        flash("組裝人員姓名已更新；既有報工紀錄仍保留原姓名", "success")
    except ValueError as exc:
        flash(str(exc), "error")
    return redirect(url_for("main.assembly_workers"))


@bp.post("/assembly-workers/<int:worker_id>/delete")
def assembly_worker_delete(worker_id):
    try:
        delete_assembly_worker(worker_id, request.form.get("changed_by", "admin"))
        flash("組裝人員已刪除；既有報工紀錄仍保留原姓名", "success")
    except ValueError as exc:
        flash(str(exc), "error")
    return redirect(url_for("main.assembly_workers"))


@bp.get("/jobs/new")
def job_new():
    model_id = request.args.get("model_id")
    flow = request.args.get("flow", "standard")
    if flow not in {"standard", "r", "ttj"}:
        return redirect(url_for("main.assembly_home"))
    return render_job_form(flow, model_id)


def render_job_form(flow, model_id, serial_text="", chosen_worker="", serial_year=None, serial_suffixes=None):
    source_models = list_selectable_models() if flow == "ttj" else list_models(True)
    models = [model for model in source_models if assembly_model_group(model["model_name"]) == flow]
    ttj_model_groups = []
    if flow == "ttj":
        grouped = {series: [] for series in TTJ_SERIES}
        for model in models:
            grouped[ttj_series(model["model_name"])].append(model)
        ttj_model_groups = [
            (
                series,
                [model for model in grouped[series] if re.fullmatch(r"(?:A|H)?TTJ-\d+[A-Z]?(?:/\d+[A-Z]?)*", model["model_name"], re.IGNORECASE)],
                [model for model in grouped[series] if not re.fullmatch(r"(?:A|H)?TTJ-\d+[A-Z]?(?:/\d+[A-Z]?)*", model["model_name"], re.IGNORECASE)],
            )
            for series in TTJ_SERIES if grouped[series]
        ]
    selected = next((model for model in models if str(model["id"]) == str(model_id)), None)
    serial_values = list(serial_suffixes[:30]) if serial_suffixes is not None else (serial_text.split("\n")[:30] if serial_text else [])
    if serial_suffixes is None and flow == "ttj" and serial_values:
        matches = [re.fullmatch(r"L(\d{1,2})-(.+)", value.strip(), re.IGNORECASE) if value.strip() else None for value in serial_values]
        years = {match.group(1) for match in matches if match}
        if len(years) == 1 and all(match or not value.strip() for match, value in zip(matches, serial_values)):
            serial_year = years.pop()
            serial_values = [match.group(2) if match else "" for match in matches]
    serial_values.extend([""] * (30 - len(serial_values)))
    selected_series = ttj_series(selected["model_name"]) if selected else (ttj_model_groups[0][0] if ttj_model_groups else None)
    return render_template("job_new.html", models=models, ttj_model_groups=ttj_model_groups, workers=list_assembly_workers(True), selected_model=selected["id"] if selected else None, selected_model_record=selected, selected_series=selected_series, is_five_axis=bool(selected and is_five_axis_model(selected)), assembly_stages=ASSEMBLY_STAGES, flow=flow, serial_values=serial_values, serial_year=serial_year or "", chosen_worker=chosen_worker)


@bp.get("/jobs/tailstock")
def tailstock_job_selector():
    return render_template("tailstock_job_selector.html")


@bp.post("/jobs")
def job_create():
    try:
        model_id = int(request.form["model_id"])
        flow = request.form.get("flow", "standard")
        model = get_db().execute("SELECT model_name FROM model_master WHERE id=?", (model_id,)).fetchone()
        if not model or assembly_model_group(model["model_name"]) != flow:
            raise ValueError("機型與組裝流程不符，請重新選擇")
        worker = get_assembly_worker(request.form.get("operator_name", ""))
        if not worker:
            raise ValueError("請先選擇有效的組裝人員；如清單沒有該人員，請先新增組裝人員")
        if flow == "ttj":
            model_id = selectable_model_id(model_id)
            if "serial_suffixes" in request.form:
                suffixes = request.form.getlist("serial_suffixes")
                year = request.form.get("serial_year", "").strip()
                if any(suffix.strip() for suffix in suffixes) and (not year.isdecimal() or not 1 <= int(year) <= 99):
                    raise ValueError("請輸入 1 至 99 的共用年號，例如 17")
                serial_text = "\n".join(f"L{int(year):02d}-{suffix.strip()}" if suffix.strip() else "" for suffix in suffixes)
            else:
                serial_text = "\n".join(request.form.getlist("serial_numbers")) if "serial_numbers" in request.form else request.form.get("serials")
            batch_id, _ = create_serial_list_batch(model_id, serial_text, worker["name"])
        else:
            starting_number = int(request.form.get("starting_number", ""))
            ending_number = int(request.form.get("ending_number", ""))
            if ending_number < starting_number:
                raise ValueError("結束流水號不得小於起始流水號")
            product_count = ending_number - starting_number + 1
            if "year_code" in request.form:
                year_code = request.form.get("year_code", "").strip()
                if not year_code.isdecimal() or not 1 <= int(year_code) <= 99:
                    raise ValueError("請輸入 1 至 99 的年號，例如 17 或 18")
                manufacturing_year = int(year_code) + 2009
            else:
                manufacturing_year = request.form.get("manufacturing_year")
            batch_id, _ = create_batch(model_id, manufacturing_year, starting_number, product_count, worker["name"], request.form.get("assembly_stage"))
        ensure_barcodes(batch_id)
        return redirect(url_for("main.print_batch", batch_id=batch_id))
    except (ValueError, KeyError) as exc:
        flash(str(exc), "error")
        if request.form.get("flow") == "ttj":
            if "serial_suffixes" in request.form:
                return render_job_form("ttj", request.form.get("model_id"), chosen_worker=request.form.get("operator_name", ""), serial_year=request.form.get("serial_year", ""), serial_suffixes=request.form.getlist("serial_suffixes")), 400
            serial_text = "\n".join(request.form.getlist("serial_numbers")) if "serial_numbers" in request.form else request.form.get("serials", "")
            return render_job_form("ttj", request.form.get("model_id"), serial_text, request.form.get("operator_name", "")), 400
        return redirect(url_for("main.job_new", flow=request.form.get("flow", "standard"), model_id=request.form.get("model_id")))


@bp.get("/batches/<batch_id>/print")
def print_batch(batch_id):
    batch = get_batch(batch_id)
    if not batch:
        return "找不到批次", 404
    jobs = ensure_barcodes(batch_id)
    records = get_db().execute("SELECT * FROM barcode_record WHERE batch_id=? OR job_run_id IN (SELECT job_run_id FROM job_run WHERE batch_id=?) ORDER BY barcode_scope, CASE barcode_type WHEN 'START' THEN 0 WHEN 'FINISH' THEN 1 ELSE 2 END, job_run_id", (batch_id, batch_id)).fetchall()
    return render_template("print_batch.html", batch=batch, jobs=jobs, records=records, code128_svg=code128_svg)


@bp.post("/batches/<batch_id>/complete-for-test")
def batch_complete_for_test(batch_id):
    if request.form.get("confirmation") != "測試完成":
        flash("請確認這是測試批次後再略過條碼", "error")
        return redirect(url_for("main.print_batch", batch_id=batch_id))
    try:
        count = complete_batch_for_test(batch_id)
        flash(f"測試略過條碼完成：{count} 台機台已完成組立，可進行入庫與後續測試", "success")
    except ValueError as exc:
        flash(str(exc), "error")
    return redirect(url_for("main.print_batch", batch_id=batch_id))


@bp.get("/batches/recent")
def recent_batches():
    token = session.get("batch_delete_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["batch_delete_token"] = token
    return render_template("batches.html", batches=list_recent_batches(), csrf_token=token)


@bp.post("/batches/<batch_id>/delete")
def batch_delete(batch_id):
    token = session.get("batch_delete_token", "")
    if not token or not hmac.compare_digest(token, request.form.get("csrf_token", "")):
        flash("刪除確認已失效，請重新開啟最近批次", "error")
        return redirect(url_for("main.recent_batches"))
    try:
        backup, removed = delete_batch(
            batch_id,
            request.form.get("expected_batch_id", ""),
            request.form.get("confirmation", ""),
            current_app.config["BACKUP_DIRECTORY"],
        )
        flash(f"批次已刪除；已先備份至 {backup.name}。刪除筆數：{sum(removed.values())}", "success")
    except (ValueError, OSError, sqlite3.Error) as exc:
        flash(f"沒有刪除批次：{exc}", "error")
    return redirect(url_for("main.recent_batches"))


@bp.route("/scan", methods=["GET", "POST"])
def scan_page():
    if "scanner_id" not in session:
        session["scanner_id"] = secrets.token_urlsafe(24)
    if request.method == "POST":
        payload = request.form.get("payload", "")
        result = scan(payload, "scanner", session["scanner_id"])
        result["payload"] = payload
        return render_template("scan.html", result=result)
    return render_template("scan.html", result=None)


@bp.get("/scan/pause-barcode")
def pause_barcode():
    from .services import PAUSE_BARCODE
    return render_template("pause_barcode.html", barcode=PAUSE_BARCODE, code128_svg=code128_svg)


@bp.get("/api/portal/v1/active-work")
def portal_active_work():
    from .portal import active_work
    key = current_app.config.get("PORTAL_SERVICE_KEY", "")
    supplied = request.headers.get("Authorization", "")
    expected = "Bearer " + key
    if not key or not hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8")):
        response = jsonify(error="unauthorized")
        response.status_code = 401
    else:
        try:
            response = jsonify(active_work(get_db()))
        except (sqlite3.Error, ValueError, OverflowError):
            response = jsonify(error="service_unavailable")
            response.status_code = 503
    response.headers["Cache-Control"] = "no-store"
    return response


@bp.post("/api/scan")
def api_scan():
    data = request.json if request.is_json else request.form
    result = scan(data.get("payload", ""), data.get("operator_name", "scanner"), data.get("scanner_id"))
    return jsonify(result), 200 if result["result"] in {"success", "duplicate"} else 400


@bp.route("/reports", methods=["GET", "POST"])
def reports():
    filters = request.form.to_dict() if request.method == "POST" else request.args.to_dict()
    detail_tab = filters.get("detail_tab") or filters.get("status_group") or "incomplete"
    if detail_tab not in {"incomplete", "finished", "cancelled"}:
        detail_tab = "incomplete"
    base_filters = {key: value for key, value in filters.items() if key not in {"detail_tab", "page"}}
    # The status group and the detail tab both select a product group.
    # Keep pause filtering independent so the incomplete tab can show pauses.
    if base_filters.get("status_group") in {"incomplete", "finished"}:
        base_filters.pop("status_group")
    rows = query_report(base_filters)
    groups = {
        "incomplete": [row for row in rows if row["status"] in {"created", "started"}],
        "finished": [row for row in rows if row["status"] == "finished"],
        "cancelled": [row for row in rows if row["status"] == "cancelled"],
    }
    if base_filters.get("status_group") == "paused":
        detail_tab = "incomplete"
    elif base_filters.get("status_group") == "cancelled":
        detail_tab = "cancelled"
    page_size = 25
    detail_rows = groups[detail_tab]
    page_count = max(1, (len(detail_rows) + page_size - 1) // page_size)
    try:
        page = max(1, min(int(filters.get("page", 1)), page_count))
    except (TypeError, ValueError):
        page = 1
    def detail_url(tab, page_number=1):
        link_filters = dict(base_filters)
        if link_filters.get("status_group") == "paused" and tab != "incomplete":
            link_filters.pop("status_group")
        if link_filters.get("status_group") == "cancelled" and tab != "cancelled":
            link_filters.pop("status_group")
        return url_for("main.reports", **link_filters, detail_tab=tab, page=page_number)
    tabs = [
        {"key": key, "title": title, "count": len(groups[key]), "url": detail_url(key)}
        for key, title in (("incomplete", "未完成"), ("finished", "已完成"), ("cancelled", "已取消"))
        if key != "cancelled" or groups[key] or detail_tab == "cancelled"
    ]
    summary_rows = groups[filters["status_group"]] if filters.get("status_group") in {"incomplete", "finished"} else rows
    return render_template(
        "reports.html", rows=rows, detail_rows=detail_rows[(page-1)*page_size:page*page_size],
        detail_tab=detail_tab, tabs=tabs, page=page, page_count=page_count,
        detail_total=len(detail_rows), previous_url=detail_url(detail_tab, page-1) if page > 1 else None,
        next_url=detail_url(detail_tab, page+1) if page < page_count else None,
        summaries=summarize_report_by_operator(summary_rows), filters=filters, operators=list_report_operators(),
    )


@bp.post("/reports/export")
def reports_export():
    filters = request.form.to_dict()
    tab = filters.pop("detail_tab", None)
    filters.pop("page", None)
    if tab in {"incomplete", "finished", "cancelled"}:
        if filters.get("status_group") not in {"paused"}:
            filters["status_group"] = tab
        elif tab != "incomplete":
            filters["status_group"] = tab
    rows = query_report(filters)
    tmp = tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False)
    tmp.close()
    export_xlsx(rows, tmp.name)
    filename = "INTJR_報工報表_" + datetime.now().strftime("%Y%m%d_%H%M") + ".xlsx"
    return send_file(tmp.name, as_attachment=True, download_name=filename)


@bp.get("/production-management")
def production_management():
    model_id = request.args.get("model_id", type=int)
    page = max(1, request.args.get("page", 1, type=int))
    summary, machines = production_inventory()
    stock_models = [row for row in summary if row["available_count"]]
    pending_inventory_machines = [machine for machine in machines if not machine["painted_at"]]
    if model_id:
        summary = [row for row in summary if row["model_id"] == model_id]
        machines = [machine for machine in machines if machine["model_id"] == model_id]
    available_machines = [machine for machine in machines if machine["painted_at"] and not machine["assignment_id"]]
    page_size = 15
    available_count = len(available_machines)
    page_count = max(1, (available_count + page_size - 1) // page_size)
    page = min(page, page_count)
    return render_template(
        "production_management.html",
        available_machines=available_machines[(page - 1) * page_size:page * page_size],
        inventory_page=page,
        inventory_page_count=page_count,
        inventory_total=available_count,
        pending_inventory_machines=pending_inventory_machines,
        inventory_summary=[row for row in summary if row["available_count"] and (not model_id or row["model_id"] == model_id)],
        stock_models=stock_models,
        selected_model_id=model_id,
        today=date.today().isoformat(),
    )


@bp.get("/assignment")
def assignment_home():
    return render_template("assignment_home.html")


@bp.route("/center-height", methods=["GET", "POST"])
def center_height():
    if request.method == "POST":
        serial = request.form.get("product_serial", "")
        try:
            machine = record_inspection_by_serial(
                serial,
                request.form,
                request.form.get("operator_name", "三次元"),
            )
            flash(f"{machine['product_serial']} 的三次元量測值已儲存", "success")
        except ValueError as exc:
            flash(str(exc), "error")
        return redirect(url_for("main.center_height", q=serial, profile=request.form.get("profile", "")))
    query = request.args.get("q", "").strip()
    machines, category, series, profile = list_categorized_inspection_machines(
        query,
        request.args.get("category", ""),
        request.args.get("series", ""),
        request.args.get("profile", ""),
    )
    total = len(machines)
    page_count = max(1, (total + 24) // 25)
    page = min(page_count, max(1, request.args.get("page", 1, type=int)))
    machines = machines[(page - 1) * 25:page * 25]
    details = inspection_list_details([machine["id"] for machine in machines])
    groups = get_db().execute(
        """SELECT import_sheet AS name, MIN(id) AS machine_id, COUNT(*) AS quantity
           FROM production_machine WHERE import_sheet IS NOT NULL
           GROUP BY import_sheet ORDER BY import_sheet COLLATE NOCASE"""
    ).fetchall()
    return render_template(
        "center_height.html", groups=groups,
        machines=machines,
        details=details,
        page=page,
        page_count=page_count,
        total=total,
        query=query,
        category=category,
        series=series,
        categories={"all": "全部", **CATEGORIES},
        series_options_by_category=SERIES_OPTIONS_BY_CATEGORY,
        profile=profile,
        fields=FIELDS,
        metric_keys=tuple(dict.fromkeys(key for _, keys in PROFILES.values() for key in keys)) if profile == "all" else PROFILES[profile][1],
        calibration_fields=CALIBRATION_FIELDS,
        export_years=available_inspection_years(get_db()) or [date.today().year],
    )



@bp.get("/center-height/history")
def center_height_history():
    db = get_db()
    layouts = {layout["name"]: layout for layout in SOURCE_LAYOUTS}
    sheet = request.args.get("sheet", next(iter(layouts)))
    if sheet not in layouts:
        abort(400)
    query = request.args.get("q", "").strip()
    exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='excel_history_row'").fetchone()
    rows = []
    total = 0
    page = 1
    pages = 1
    if exists:
        params = (sheet, f"%{query}%")
        total = db.execute("SELECT COUNT(*) FROM excel_history_row WHERE sheet=? AND serial LIKE ?", params).fetchone()[0]
        pages = max(1, (total + 24) // 25)
        page = min(pages, max(1, request.args.get("page", 1, type=int)))
        rows = [json.loads(row[0]) for row in db.execute(
            "SELECT values_json FROM excel_history_row WHERE sheet=? AND serial LIKE ? ORDER BY row_number LIMIT 25 OFFSET ?",
            (*params, (page - 1) * 25),
        )]
    return render_template("center_height_history.html", sheets=layouts, sheet=sheet,
                           headers=layouts[sheet]["headers"], rows=rows, query=query,
                           page=page, pages=pages, total=total)


@bp.get("/center-height/export")
def center_height_export():
    years = available_inspection_years(get_db())
    year = request.args.get("year", type=int) or (years[0] if years else date.today().year)
    scope = request.args.get("scope")
    if scope not in (None, "all", "series"):
        abort(400)
    series = request.args.get("series", "") if scope != "all" else None
    if not series:
        series = None if scope != "series" else ""
    try:
        output = export_inspection_workbook(get_db(), year, series)
    except ValueError as exc:
        flash(str(exc), "error")
        return redirect(url_for("main.center_height"))
    filename = f"三次元製造表_{year}_{series or '全部'}.xlsx"
    return send_file(output, as_attachment=True, download_name=filename, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@bp.get("/center-height/sheet/<int:machine_id>")
def center_height_sheet(machine_id):
    machine = get_inspection_machine(machine_id)
    if machine is None:
        abort(404)
    model = machine["model_name_snapshot"]
    profile = profile_for_machine(machine)
    rows, _, _ = list_inspection_machines("", profile)
    source_group = machine["import_sheet"] if "import_sheet" in machine.keys() else None
    rows = sorted(
        (row for row in rows if
         (row.get("import_sheet") == source_group if source_group else row["model_name_snapshot"] == model)
         and profile_for_machine(row) == profile),
        key=lambda row: row["product_serial"].casefold(),
    )
    index = next(i for i, row in enumerate(rows) if row["id"] == machine_id)
    page_count = max(1, (len(rows) + 24) // 25)
    page = min(page_count, max(1, request.args.get("sheet_page", index // 25 + 1, type=int)))
    return render_template(
        "center_height_sheet.html", rows=rows[(page - 1) * 25:page * 25],
        model=source_group or model, machine_id=machine_id, page=page, page_count=page_count,
        total=len(rows), fields=FIELDS, metric_keys=PROFILES[profile][1],
        editable_keys=editable_fields(profile), calibration_fields=CALIBRATION_FIELDS,
        return_category=request.args.get("category", "all"),
        return_series=request.args.get("series", "all"),
        return_query=request.args.get("q", ""),
        return_page=max(1, request.args.get("page", 1, type=int)),
    )


@bp.post("/center-height/sheet/<int:machine_id>/save")
def center_height_sheet_save(machine_id):
    machine = get_inspection_machine(machine_id)
    if machine is None:
        abort(404)
    try:
        record_inspection_by_serial(machine["product_serial"], request.form, request.form.get("operator_name", "三次元"))
    except ValueError as exc:
        if request.accept_mimetypes.best == "application/json":
            return jsonify(error=str(exc)), 400
        flash(str(exc), "error")
    else:
        if request.accept_mimetypes.best == "application/json":
            return jsonify(ok=True)
        flash("量測值已儲存", "success")
    return redirect(url_for("main.center_height_sheet", machine_id=machine_id))


@bp.route("/center-height/machines/<int:machine_id>", methods=["GET", "POST"])
def center_height_machine(machine_id):
    machine = get_inspection_machine(machine_id)
    if machine is None:
        abort(404)
    profile = profile_for_machine(machine)
    return_query = request.values.get("q", "")
    return_page = max(1, request.values.get("page", 1, type=int))
    return_category = request.values.get("category") or category_for_model(machine["model_name_snapshot"])
    return_series = request.values.get("series") or series_for_model(machine["model_name_snapshot"])
    if request.method == "POST":
        try:
            record_inspection_by_serial(
                machine["product_serial"],
                request.form,
                request.form.get("operator_name", "三次元"),
            )
        except ValueError as exc:
            flash(str(exc), "error")
        else:
            flash(f"{machine['product_serial']} 的三次元量測值已儲存", "success")
            return redirect(url_for("main.center_height_machine", machine_id=machine_id, q=return_query, category=return_category, series=return_series, page=return_page))
    return render_template(
        "center_height_machine.html",
        machine=machine,
        profile=profile,
        metric_keys=editable_fields(profile),
        calibration_keys=[],
        fields=FIELDS,
        values=request.form if request.method == "POST" else machine["measurements"],
        return_query=return_query,
        return_page=return_page,
        return_category=return_category,
        return_series=return_series,
    )


@bp.get("/tailstock-pairing")
def tailstock_pairing():
    flash("尾座推薦已整合至訂單配單頁", "success")
    return redirect(url_for("main.orders"))


@bp.post("/tailstock-pairing")
def tailstock_pairing_create():
    try:
        body_assignment_id = int(request.form["body_assignment_id"])
        pair_tailstock(body_assignment_id, int(request.form["tailstock_machine_id"]), request.form.get("operator_name", "admin"))
        flash("尾座已依中心高度完成配對與配單", "success")
    except (ValueError, KeyError) as exc:
        flash(str(exc), "error")
    return redirect(url_for("main.tailstock_pairing"))


@bp.post("/tailstock-pairing/<int:pairing_id>/cancel")
def tailstock_pairing_cancel(pairing_id):
    try:
        unpair_tailstock(pairing_id, request.form.get("operator_name", "admin"), request.form.get("reason"))
        flash("本體尾座配對已解除；尾座已退回可用庫存", "success")
    except ValueError as exc:
        flash(str(exc), "error")
    return redirect(url_for("main.tailstock_pairing"))


@bp.get("/completed-assignments")
def completed_assignments():
    return redirect(url_for("main.orders", view="completed"))


def create_order_from_request(destination):
    try:
        model_ids = request.form.getlist("model_id")
        quantities = request.form.getlist("required_qty")
        lines = [(model_id, quantity) for model_id, quantity in zip(model_ids, quantities) if model_id or quantity]
        create_sales_order(
            request.form.get("order_no"),
            "",
            request.form.get("operator_name", "admin"),
            lines,
            customer_name=request.form.get("customer_name"),
            expected_ship_date=request.form.get("expected_ship_date"),
        )
        flash("需求單與機型需求已輸入", "success")
    except ValueError as exc:
        flash(str(exc), "error")
    return redirect(url_for(destination))


@bp.get("/orders")
def orders():
    view = request.args.get("view", "pending")
    if view not in {"pending", "completed", "history"}:
        view = "pending"
    query = (request.args.get("q") or "").strip().lower()
    source_orders = list_sales_orders(active_only=view != "history")
    if view == "pending":
        orders = [order for order in source_orders if order["assigned_qty"] < order["required_qty"]]
    elif view == "completed":
        orders = [order for order in source_orders if order["required_qty"] and order["assigned_qty"] >= order["required_qty"]]
    else:
        orders = [order for order in source_orders if not order["is_active"]]
    if query:
        orders = [order for order in orders if query in order["order_no"].lower() or query in (order["customer_name"] or "").lower()]
    pending_lines_by_order = defaultdict(list)
    for line in list_order_lines(unassigned_only=True):
        pending_lines_by_order[line["order_id"]].append(line)
    return render_template(
        "orders.html",
        orders=orders,
        selected_view=view,
        order_query=query,
        pending_lines_by_order=pending_lines_by_order,
    )


@bp.route("/orders/new", methods=["GET", "POST"])
def order_new():
    if request.method == "POST":
        return create_order_from_request("main.order_new")
    return render_template("order_new.html", models=list_selectable_models())


@bp.post("/orders")
def order_create_legacy():
    return create_order_from_request("main.orders")


@bp.post("/orders/<int:order_id>/lines")
def order_line_create(order_id):
    try:
        add_sales_order_line(order_id, int(request.form["model_id"]), request.form.get("required_qty"), request.form.get("operator_name", "admin"))
        flash("需求單明細已新增", "success")
    except (ValueError, KeyError) as exc:
        flash(str(exc), "error")
    return redirect(url_for("main.orders"))


@bp.get("/orders/<int:order_id>/edit")
def order_edit(order_id):
    order = get_sales_order(order_id)
    if not order or not order["is_active"]:
        return "找不到有效訂單", 404
    assignments_by_line = defaultdict(list)
    for assignment in list_order_assignments(order_id):
        assignments_by_line[assignment["order_line_id"]].append(assignment)
    return render_template(
        "order_edit.html",
        order=order,
        lines=list_order_lines(order_id=order_id),
        models=list_selectable_models(),
        assignments_by_line=assignments_by_line,
    )


@bp.post("/orders/<int:order_id>/update")
def order_update(order_id):
    try:
        update_sales_order(order_id, request.form.get("order_no"), request.form.get("customer_name"), request.form.get("expected_ship_date"), request.form.get("operator_name", "admin"))
        flash("訂單基本資料已更新", "success")
    except ValueError as exc:
        flash(str(exc), "error")
    return redirect(url_for("main.order_edit", order_id=order_id))


@bp.post("/orders/<int:order_id>/lines/<int:line_id>/update")
def order_line_update(order_id, line_id):
    try:
        update_sales_order_line(order_id, line_id, request.form.get("model_id"), request.form.get("required_qty"), request.form.get("operator_name", "admin"))
        flash("訂單機型需求已更新", "success")
    except ValueError as exc:
        flash(str(exc), "error")
    return redirect(url_for("main.order_edit", order_id=order_id))


@bp.post("/orders/<int:order_id>/lines/<int:line_id>/delete")
def order_line_delete(order_id, line_id):
    try:
        delete_sales_order_line(order_id, line_id, request.form.get("operator_name", "admin"))
        flash("訂單機型需求已移除", "success")
    except ValueError as exc:
        flash(str(exc), "error")
    return redirect(url_for("main.order_edit", order_id=order_id))


@bp.post("/orders/<int:order_id>/cancel")
def order_cancel(order_id):
    try:
        cancel_sales_order(order_id, request.form.get("operator_name", "admin"))
        flash("訂單已取消；已配機台已退回可用庫存", "success")
    except ValueError as exc:
        flash(str(exc), "error")
        return redirect(url_for("main.order_edit", order_id=order_id))
    return redirect(url_for("main.orders"))


@bp.post("/orders/<int:order_id>/delete")
def order_delete(order_id):
    try:
        delete_sales_order(order_id, request.form.get("operator_name", "admin"))
        flash("訂單已永久刪除；已配機台已退回可用庫存", "success")
    except ValueError as exc:
        flash(str(exc), "error")
        return redirect(url_for("main.order_edit", order_id=order_id))
    return redirect(url_for("main.orders"))


@bp.get("/orders/<int:order_id>/assignment")
def order_assignment(order_id):
    order = get_sales_order(order_id)
    if not order:
        return "找不到需求單", 404
    lines = list_order_lines(order_id=order_id)
    available_by_model = {line["model_id"]: list_available_inventory_machines(line["model_id"]) for line in lines}
    return render_template(
        "order_assignment.html",
        order=order,
        lines=lines,
        available_by_model=available_by_model,
        tailstock_recommendations=get_order_tailstock_recommendations(order_id),
    )


@bp.post("/orders/<int:order_id>/lines/<int:line_id>/assign")
def order_line_assign(order_id, line_id):
    try:
        line = next((item for item in list_order_lines(order_id=order_id) if item["id"] == line_id), None)
        if not line:
            raise ValueError("找不到此需求單的機型需求")
        count = assign_machines(request.form.getlist("machine_id"), line_id, request.form.get("operator_name", "admin"))
        flash(f"已將 {count} 台 {line['model_name']} 機台配給需求單 {line['order_no']}", "success")
    except ValueError as exc:
        flash(str(exc), "error")
    return redirect(url_for("main.order_assignment", order_id=order_id))


@bp.post("/orders/<int:order_id>/tailstock-pairings")
def order_tailstock_pair(order_id):
    try:
        pair_tailstock(
            int(request.form["body_assignment_id"]),
            int(request.form["tailstock_machine_id"]),
            request.form.get("operator_name", "admin"),
        )
        flash("尾座已依中心高完成配單", "success")
    except (ValueError, KeyError) as exc:
        flash(str(exc), "error")
    return redirect(url_for("main.order_assignment", order_id=order_id))


@bp.post("/production-management/machines/<int:machine_id>/assign")
def machine_assign(machine_id):
    try:
        assign_machine(machine_id, int(request.form["order_line_id"]), request.form.get("operator_name", "admin"))
        flash("製號已配給需求單", "success")
    except (ValueError, KeyError) as exc:
        flash(str(exc), "error")
    return redirect(url_for("main.production_management", model_id=request.form.get("model_id") or None))


@bp.post("/production-management/assignments/<int:assignment_id>/unassign")
def machine_unassign(assignment_id):
    try:
        unassign_machine(assignment_id, request.form.get("operator_name", "admin"), request.form.get("reason"))
        flash("配單已取消，製號已退回已噴漆可用庫存", "success")
    except ValueError as exc:
        flash(str(exc), "error")
    order_id = request.form.get("order_id", type=int)
    if order_id:
        return redirect(url_for("main.order_edit", order_id=order_id))
    return redirect(url_for("main.orders", view="completed"))


@bp.post("/production-management/assignments/<int:assignment_id>/reassign")
def machine_reassign(assignment_id):
    try:
        reassign_machine(assignment_id, int(request.form["order_line_id"]), request.form.get("operator_name", "admin"), request.form.get("reason", "改配"))
        flash("製號已改配；原需求單明細已自動回復", "success")
    except (ValueError, KeyError) as exc:
        flash(str(exc), "error")
    return redirect(url_for("main.production_management", model_id=request.form.get("model_id") or None))


@bp.post("/production-management/machines/<int:machine_id>/paint-complete")
def machine_paint_complete(machine_id):
    try:
        mark_machine_painted(machine_id, request.form.get("painted_at"), request.form.get("operator_name", "admin"))
        flash("已登記噴漆完成，機台已入庫並列入可配單庫存", "success")
    except ValueError as exc:
        flash(str(exc), "error")
    return redirect(url_for("main.production_management", model_id=request.form.get("model_id") or None))


@bp.post("/production-management/paint-complete")
def machine_paint_complete_by_serial():
    try:
        machine = mark_machine_painted_by_serial(
            request.form.get("product_serial"),
            request.form.get("painted_at"),
            request.form.get("operator_name", "admin"),
        )
        flash(f"{machine['product_serial']}（{machine['model_name_snapshot']}）已登記噴漆完成並入庫", "success")
    except ValueError as exc:
        flash(str(exc), "error")
    return redirect(url_for("main.production_management", model_id=request.form.get("model_id") or None))


@bp.post("/production-management/paint-complete-selected")
def machine_paint_complete_selected():
    try:
        serials = mark_machines_painted(request.form.getlist("machine_id"), request.form.get("painted_at"), request.form.get("operator_name", "admin"))
        flash(f"已確認 {len(serials)} 台機台入庫：{'、'.join(serials)}", "success")
    except ValueError as exc:
        flash(str(exc), "error")
    return redirect(url_for("main.production_management"))


@bp.post("/production-management/machines/<int:machine_id>/note")
def production_machine_note(machine_id):
    try:
        update_production_machine_note(machine_id, request.form.get("note"), request.form.get("operator_name", "admin"))
        flash("機台備註已儲存", "success")
    except ValueError as exc:
        flash(str(exc), "error")
    return redirect(url_for("main.production_management", model_id=request.form.get("model_id") or None))


@bp.post("/jobs/<job_run_id>/quantity")
def quantity_update(job_run_id):
    try:
        correct_actual_qty(job_run_id, request.form.get("actual_qty"), request.form.get("operator_name", "admin"))
        flash("完成量已更正並寫入稽核紀錄", "success")
    except ValueError as exc:
        flash(str(exc), "error")
    return redirect(url_for("main.reports"))


@bp.get("/settings")
def settings():
    return render_template("settings.html")


@bp.route("/debug/clear", methods=["GET", "POST"])
def debug_clear():
    if request.method == "POST":
        token = session.get("debug_clear_token", "")
        if not token or not hmac.compare_digest(token, request.form.get("csrf_token", "")):
            flash("清除確認已失效，請重新開啟頁面", "error")
            return redirect(url_for("main.debug_clear"))
        try:
            backup, removed = clear_debug_data(
                request.form.getlist("items"),
                request.form.get("confirmation", ""),
                current_app.config["BACKUP_DIRECTORY"],
            )
            session.pop("debug_clear_token", None)
            flash(f"清除完成；已先備份至 {backup}。清除筆數：{sum(removed.values())}", "success")
        except (ValueError, OSError, sqlite3.Error) as exc:
            flash(f"沒有清除資料：{exc}", "error")
        return redirect(url_for("main.debug_clear"))
    token = session.get("debug_clear_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["debug_clear_token"] = token
    return render_template("debug_clear.html", counts=debug_clear_counts(), choices=DEBUG_CLEAR_CHOICES, csrf_token=token)


@bp.route("/backup", methods=["GET", "POST"])
def backup():
    try:
        target = backup_database(current_app.config["BACKUP_DIRECTORY"])
        flash(f"備份完成：{target.name}", "success")
    except Exception as exc:
        flash(f"備份失敗：{exc}", "error")
    return redirect(url_for("main.index"))


@bp.post("/restore")
def restore():
    source = request.form.get("source_path", "").strip()
    try:
        restore_database(source, current_app.config["DATABASE"], current_app.config["BACKUP_DIRECTORY"], request.form.get("operator_name", "admin"))
        flash("還原完成，請重新啟動應用程式以重新建立資料庫連線", "success")
    except Exception as exc:
        flash(f"還原失敗：{exc}", "error")
    return redirect(url_for("main.settings"))

