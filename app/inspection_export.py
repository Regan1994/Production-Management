"""Export CMM records in the column layout of the manufacturing workbook."""

import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, Side
from openpyxl.utils import get_column_letter

from .inspection import FIELDS, PROFILES, SERIES_BY_CATEGORY, SERIES_PROFILE, series_for_model
from .inspection_export_layout import SOURCE_LAYOUTS


SERIAL_RE = re.compile(r"^([A-Za-z]+)(\d{2})-")
TAIPEI = timezone(timedelta(hours=8))
PREFIX_LAYOUT = {
    prefix: layout
    for layout in SOURCE_LAYOUTS
    for prefix in layout["prefixes"]
}


def available_inspection_years(db):
    """Manufacturing years from created serials, including legacy jobs."""
    years = set()
    for serial, stored_year, created_at in db.execute(
        "SELECT product_serial,manufacturing_year,created_at FROM job_run WHERE product_serial IS NOT NULL"
    ):
        year = _manufacturing_year(stored_year, created_at)
        if year is not None:
            years.add(year)
    columns = {r[1] for r in db.execute("PRAGMA table_info(production_machine)")}
    if "import_sheet" in columns:
        for (stamp,) in db.execute("SELECT completed_at FROM production_machine WHERE import_sheet IS NOT NULL"):
            day = _date_from_timestamp(stamp)
            if day:
                years.add(day.year)
    return sorted(years, reverse=True)


def _manufacturing_year(stored_year, created_at):
    if stored_year is not None:
        return int(stored_year)
    created_date = _date_from_timestamp(created_at)
    return created_date.year if created_date else None


def _safe_text(value):
    text = str(value or "")
    return "'" + text if text[:1] in {"=", "+", "-", "@"} else text


def _date_from_timestamp(value):
    if not value:
        return None
    try:
        stamp = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(TAIPEI).date()


def _numeric(value):
    if value in (None, ""):
        return None
    try:
        return float(Decimal(str(value)))
    except InvalidOperation:
        return _safe_text(value)


def _layout_for_job(job):
    match = SERIAL_RE.match(job["product_serial"] or "")
    return PREFIX_LAYOUT.get(match.group(1).upper()) if match else None


def _extra_layout(series):
    label = next(
        (options[series] for options in SERIES_BY_CATEGORY.values() if series in options),
        "未分類",
    )
    name = re.sub(r"[\\/*?:\[\]]", "-", label)[:31]
    profile = SERIES_PROFILE.get(series, "other")
    keys = PROFILES[profile][1]
    return {
        "name": name,
        "title": f"機種:{label}",
        "header_row": 2,
        "headers": ["製號", "客戶", "機型", "保修卡號", "單號", *[FIELDS[key][0] for key in keys], "完成日", "備註"],
        "widths": [13, 20, 25, 18, 14, *([15] * len(keys)), 14, 28],
        "profile": profile,
    }


def _created_jobs(db, year, series):
    """One row per serial, preferring the completed combination stage."""
    grouped = defaultdict(list)
    for row in db.execute(
        """SELECT product_serial,model_name_snapshot,manufacturing_year,created_at,assembly_stage,status,id
           FROM job_run WHERE product_serial IS NOT NULL ORDER BY id"""
    ):
        if _manufacturing_year(row["manufacturing_year"], row["created_at"]) != year:
            continue
        if series and series_for_model(row["model_name_snapshot"]) != series:
            continue
        grouped[row["product_serial"].casefold()].append(dict(row))
    jobs = []
    for rows in grouped.values():
        jobs.append(max(rows, key=lambda row: (
            row["assembly_stage"] == "組" and row["status"] == "finished",
            row["status"] == "finished",
            row["assembly_stage"] == "組",
            row["id"],
        )))
    columns = {r[1] for r in db.execute("PRAGMA table_info(production_machine)")}
    if "import_sheet" in columns:
        for row in db.execute("""SELECT id,product_serial,model_name_snapshot,completed_at,import_sheet
                                 FROM production_machine WHERE import_sheet IS NOT NULL"""):
            day = _date_from_timestamp(row["completed_at"])
            if day and day.year == year and (not series or series_for_model(row["model_name_snapshot"]) == series):
                jobs.append(dict(row))
    return sorted(jobs, key=lambda row: row["product_serial"].casefold())


def _machine_data(db):
    machines = {row["product_serial"].casefold(): dict(row) for row in db.execute("SELECT * FROM production_machine")}
    metrics = defaultdict(dict)
    times = defaultdict(list)
    for row in db.execute("SELECT machine_id,metric_key,value_text,updated_at FROM machine_inspection_metric"):
        metrics[row["machine_id"]][row["metric_key"]] = row["value_text"]
        if row["updated_at"]:
            times[row["machine_id"]].append(row["updated_at"])
    orders = {
        row["machine_id"]: (row["customer_name"], row["order_no"])
        for row in db.execute(
            """SELECT ma.machine_id,so.customer_name,so.order_no
               FROM machine_assignment ma
               JOIN sales_order_line sol ON sol.id=ma.order_line_id
               JOIN sales_order so ON so.id=sol.order_id
               WHERE ma.unassigned_at IS NULL"""
        )
    }
    return machines, metrics, times, orders


def _record_values(job, layout, machine, metrics, times, order):
    values = [_safe_text(job["product_serial"]), _safe_text(order[0] or (machine.get("import_customer") if machine else None)), _safe_text(job["model_name_snapshot"]), _safe_text(machine.get("import_warranty")) if machine else None, _safe_text(order[1])]
    metric_values = metrics.get(machine["id"], {}) if machine else {}
    for key in PROFILES[layout["profile"]][1]:
        if key == "center_height":
            height = machine["center_height_microns"] if machine else None
            values.append(height / 1000 if height is not None else None)
        else:
            raw = metric_values.get(key)
            values.append(_safe_text(raw) if raw is not None and FIELDS[key][1] == "text" else _numeric(raw))
    timestamps = times.get(machine["id"], [])[:] if machine else []
    if machine and machine["center_height_measured_at"]:
        timestamps.append(machine["center_height_measured_at"])
    completion = max((day for stamp in timestamps if (day := _date_from_timestamp(stamp)) is not None), default=None)
    if machine and machine.get("import_sheet"):
        completion = _date_from_timestamp(machine["completed_at"])
    values.extend([completion, _safe_text(machine["note"]) if machine and machine["note"] else None])
    return values


def _write_sheet(workbook, layout, jobs, machines, metrics, times, orders):
    sheet = workbook.create_sheet(layout["name"])
    sheet["A1"] = layout["title"]
    sheet["A1"].font = Font(name="標楷體", size=14, bold=True)
    header_row = layout["header_row"]
    edge = Side(style="thin", color="B8B8B8")
    for col, (header, width) in enumerate(zip(layout["headers"], layout["widths"]), 1):
        cell = sheet.cell(header_row, col, header.replace("分度精度", "分割精度"))
        cell.font = Font(name="標楷體", size=12, bold=True)
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = Border(bottom=edge)
        sheet.column_dimensions[get_column_letter(col)].width = width
    sheet.row_dimensions[header_row].height = 48
    for row_number, job in enumerate(jobs, header_row + 1):
        machine = machines.get(job["product_serial"].casefold())
        order = orders.get(machine["id"], (None, None)) if machine else (None, None)
        values = _record_values(job, layout, machine, metrics, times, order)
        for col, value in enumerate(values, 1):
            cell = sheet.cell(row_number, col, value)
            cell.font = Font(name="標楷體", size=11)
            cell.alignment = Alignment(vertical="center", wrap_text=col in (2, 3, len(values)))
            cell.border = Border(bottom=Side(style="hair", color="D9D9D9"))
            if col in range(6, len(values) - 1) and isinstance(value, (float, int)):
                cell.number_format = "0.000"
            if col == len(values) - 1 and value is not None:
                cell.number_format = "yyyy-mm-dd"
    sheet.freeze_panes = f"B{header_row + 1}"
    sheet.auto_filter.ref = f"A{header_row}:{get_column_letter(len(layout['headers']))}{max(header_row + 1, header_row + len(jobs))}"


def export_inspection_workbook(db, year, series=None):
    """Return a downloadable XLSX; never copy source workbook data rows."""
    if not 2010 <= int(year) <= 2108:
        raise ValueError("製造年度不正確")
    if series is not None and series not in SERIES_PROFILE:
        raise ValueError("機型系列不正確")
    jobs = _created_jobs(db, int(year), series)
    grouped = defaultdict(list)
    extras = {}
    for job in jobs:
        source_sheet = job.get("import_sheet")
        layout = next((item for item in SOURCE_LAYOUTS if item["name"] == source_sheet), None) if source_sheet else _layout_for_job(job)
        if layout is None:
            job_series = series_for_model(job["model_name_snapshot"])
            layout = extras.setdefault(job_series, _extra_layout(job_series))
        grouped[layout["name"]].append(job)
    if series is None:
        layouts = [*SOURCE_LAYOUTS, *extras.values()]
    else:
        layouts = [layout for layout in SOURCE_LAYOUTS if layout["name"] in grouped]
        layouts.extend(extras.values())
        if not layouts:
            layouts = [_extra_layout(series)]
    machines, metrics, times, orders = _machine_data(db)
    workbook = Workbook()
    workbook.remove(workbook.active)
    for layout in layouts:
        _write_sheet(workbook, layout, grouped.get(layout["name"], []), machines, metrics, times, orders)
    output = BytesIO()
    workbook.save(output)
    output.seek(0)
    return output
