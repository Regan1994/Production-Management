import sqlite3
from pathlib import Path

import pytest

from app import create_app as build_app
from app.db import get_db
from app.services import add_sales_order_line, assign_machine, backup_database, complete_batch_for_test, create_assembly_worker, create_batch, create_machine_range, create_model, create_sales_order, create_serial_list_batch, delete_assembly_worker, delete_batch, ensure_barcodes, format_datetime, format_duration, get_assembly_worker, get_job, get_order_tailstock_recommendations, get_tailstock_candidates, is_tailstock_model, list_order_lines, machine_ids_from_numbers, mark_machine_painted, mark_machine_painted_by_serial, pair_tailstock, parse_payload, production_inventory, query_report, record_center_height_by_serial, record_inspection_by_serial, list_inspection_machines, reassign_machine, restore_database, scan, set_assembly_worker_active, set_setting, status_label, summarize_report_by_operator, unassign_machine, update_assembly_worker, verify_sqlite_backup


def setup_data(app):
    with app.app_context():
        model_id = create_model("HR-255", "HR255")
        machine_ids = create_machine_range(model_id, "E", 1, 10, 2, "unknown")
        return model_id, machine_ids


def test_machine_range_and_unknown_semantics(app):
    model_id, machine_ids = setup_data(app)
    with app.app_context():
        rows = get_db().execute("SELECT display_no,number_semantics FROM machine_master ORDER BY number_value").fetchall()
        assert len(machine_ids) == 10
        assert [r["display_no"] for r in rows] == [f"E-{i:02d}" for i in range(1, 11)]
        assert {r["number_semantics"] for r in rows} == {"unknown"}


def test_machine_range_validates_semantics(app):
    model_id, machine_ids = setup_data(app)
    with app.app_context():
        with pytest.raises(ValueError, match="編號語意必須是 unknown、asset 或 serial"):
            create_machine_range(model_id, "X", 1, 1, 2, "future")

        assert get_db().execute("SELECT COUNT(*) AS count FROM job_run").fetchone()["count"] == 0


def test_manual_machine_numbers_validate_selection_and_reject_invalid_values(app):
    model_id, machine_ids = setup_data(app)
    with app.app_context():
        assert machine_ids_from_numbers(model_id, " 01, 03, 06 ") == [machine_ids[0], machine_ids[2], machine_ids[5]]
        for invalid in ("01,01", "01,99", "01,,02", "E-01"):
            with pytest.raises(ValueError):
                machine_ids_from_numbers(model_id, invalid)
        assert get_db().execute("SELECT COUNT(*) AS count FROM production_batch").fetchone()["count"] == 0


def test_manual_machine_numbers_reject_other_model_and_inactive_machines(app):
    model_id, machine_ids = setup_data(app)
    with app.app_context():
        other_model = create_model("FAR-210", "FAR210")
        other_machine = create_machine_range(other_model, "F", 1, 1, 2)[0]
        get_db().execute("UPDATE machine_master SET is_active=0 WHERE id=?", (machine_ids[1],))
        get_db().commit()
        for number in ("F-01", "E-02"):
            with pytest.raises(ValueError, match="機台不存在、未啟用或不屬於所選機型"):
                machine_ids_from_numbers(model_id, number)
        assert other_machine


def test_job_create_manual_selection_creates_expected_batch(client, app):
    model_id, _ = setup_data(app)
    with app.app_context():
        create_assembly_worker("operator")
    form = client.get(f"/jobs/new?model_id={model_id}")
    assert form.status_code == 200
    form_text = form.get_data(as_text=True)
    assert "起始流水號" in form_text
    assert "結束流水號" in form_text
    assert "本批台數：" in form_text
    assert 'name="year_code"' in form_text
    assert 'name="manufacturing_year"' not in form_text
    assert '<select name="assembly_stage" disabled>' in form_text
    assert form_text.count('class="job-serial-prefix">E</span>') == 2
    assert 'id="end-year-code" class="job-year-code"' in form_text
    assert 'name="starting_number"' in form_text and 'name="ending_number"' in form_text
    assert 'id="year-code" class="job-year-code-input" type="text" inputmode="numeric"' in form_text
    assert 'id="starting-number" type="text" inputmode="numeric"' in form_text
    assert 'id="ending-number" type="text" inputmode="numeric"' in form_text
    assert form_text.count('placeholder="流水號"') == 2
    assert 'name="starting_number" value="1"' not in form_text
    assert 'name="ending_number" value="1"' not in form_text
    assert "HR-255 — 製號字首：E" in form_text
    for removed in ("工單號", "產品批號", "製程", "計畫數量", "機台數字"):
        assert removed not in form_text
    response = client.post("/jobs", data={
        "model_id": str(model_id),
        "year_code": "17",
        "starting_number": "10",
        "ending_number": "19",
        "operator_name": "operator",
    })
    assert response.status_code == 302
    with app.app_context():
        jobs = get_db().execute("SELECT product_serial,machine_id,machine_no_snapshot,planned_qty,manufacturing_year FROM job_run ORDER BY id").fetchall()
        assert [row["product_serial"] for row in jobs] == [f"E17-{i}" for i in range(10, 20)]
        assert all(row["machine_id"] is None and row["machine_no_snapshot"] is None and row["planned_qty"] is None and row["manufacturing_year"] == 2026 for row in jobs)


def test_year_code_is_entered_manually_for_parallel_production_years(client, app):
    with app.app_context():
        model_id = create_model("HR-255", "HR255", serial_prefix="E")
        create_assembly_worker("operator")
    for code in ("17", "18"):
        response = client.post("/jobs", data={
            "model_id": str(model_id), "year_code": code,
            "starting_number": "1", "ending_number": "1", "operator_name": "operator",
        })
        assert response.status_code == 302
    with app.app_context():
        serials = [row[0] for row in get_db().execute("SELECT product_serial FROM job_run ORDER BY product_serial")]
        assert serials == ["E17-01", "E18-01"]
    invalid = client.post("/jobs", data={
        "model_id": str(model_id), "year_code": "", "starting_number": "2",
        "ending_number": "2", "operator_name": "operator",
    }, follow_redirects=True)
    assert "請輸入 1 至 99 的年號" in invalid.get_data(as_text=True)


def test_job_create_rejects_an_ending_number_before_the_start(client, app):
    model_id, _ = setup_data(app)
    with app.app_context():
        create_assembly_worker("operator")
    response = client.post("/jobs", data={
        "model_id": str(model_id),
        "manufacturing_year": "2026",
        "starting_number": "20",
        "ending_number": "19",
        "operator_name": "operator",
    }, follow_redirects=True)
    assert "結束流水號不得小於起始流水號" in response.get_data(as_text=True)
    with app.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM production_batch").fetchone()[0] == 0


def test_assembly_worker_can_be_renamed_or_deleted_without_changing_history(app):
    with app.app_context():
        worker_id = create_assembly_worker("王小名")
        update_assembly_worker(worker_id, "王小明")
        assert get_assembly_worker("王小明")["id"] == worker_id
        delete_assembly_worker(worker_id)
        assert get_assembly_worker("王小明") is None


def test_five_axis_stage_is_required_and_standard_four_axis_is_disabled(client, app):
    with app.app_context():
        standard_id = create_model("HR-255", "HR255")
        five_axis_id = create_model("FHR-255CL", "FHR255CL", serial_prefix="F")
        create_assembly_worker("operator")

    standard_form = client.get(f"/jobs/new?model_id={standard_id}").get_data(as_text=True)
    assert '<select name="assembly_stage" disabled>' in standard_form
    assert "不適用（標準四軸）" in standard_form

    five_axis_form = client.get(f"/jobs/new?model_id={five_axis_id}").get_data(as_text=True)
    assert '<select name="assembly_stage" required>' in five_axis_form
    for label in ("旋轉軸", "傾斜軸", "尾座", "組合"):
        assert label in five_axis_form

    missing_stage = client.post("/jobs", data={
        "model_id": str(five_axis_id),
        "manufacturing_year": "2026",
        "starting_number": "1",
        "ending_number": "1",
        "operator_name": "operator",
    })
    assert missing_stage.status_code == 302
    with app.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM production_batch").fetchone()[0] == 0

    created = client.post("/jobs", data={
        "model_id": str(five_axis_id),
        "manufacturing_year": "2026",
        "starting_number": "1",
        "ending_number": "1",
        "operator_name": "operator",
        "assembly_stage": "旋",
    })
    assert created.status_code == 302
    with app.app_context():
        batch_id = get_db().execute("SELECT batch_id FROM production_batch").fetchone()["batch_id"]
        batch = get_db().execute("SELECT assembly_stage FROM production_batch").fetchone()
        assert batch["assembly_stage"] == "旋"
        ensure_barcodes(batch_id)
        barcode = get_db().execute("SELECT payload FROM barcode_record WHERE batch_id=? AND barcode_type='START'", (batch_id,)).fetchone()
        assert parse_payload(barcode["payload"])["assembly_stage"] == "旋"

    preview = client.get(f"/batches/{batch_id}/print").get_data(as_text=True)
    assert "組裝階段：旋" in preview


def test_five_axis_same_serial_can_be_created_once_per_stage(app):
    with app.app_context():
        model_id = create_model("FHR-255CL", "FHR255CL", serial_prefix="SS")
        rotate_batch, _ = create_batch(model_id, 2026, 1, 1, "operator", "旋")
        tilt_batch, _ = create_batch(model_id, 2026, 1, 1, "operator", "傾")

        stages = get_db().execute(
            "SELECT product_serial,assembly_stage FROM job_run ORDER BY id"
        ).fetchall()
        assert [(row["product_serial"], row["assembly_stage"]) for row in stages] == [("Ss17-01", "旋"), ("Ss17-01", "傾")]
        with pytest.raises(ValueError, match="製號已存在"):
            create_batch(model_id, 2026, 1, 1, "operator", "旋")
        assert rotate_batch != tilt_batch


def test_finished_standard_job_enters_traceable_production_inventory(app):
    with app.app_context():
        model_id = create_model("HR-255", "HR255", serial_prefix="E")
        batch_id, _ = create_batch(model_id, 2026, 1, 1, "operator")
        ensure_barcodes(batch_id)
        payloads = {row["barcode_type"]: row["payload"] for row in get_db().execute("SELECT barcode_type,payload FROM barcode_record WHERE batch_id=?", (batch_id,)).fetchall()}
        assert scan(payloads["START"])["result"] == "success"
        assert scan(payloads["FINISH"])["result"] == "success"
        summary, machines = production_inventory()
        assert [(row["model_name_snapshot"], row["completed_count"], row["pending_paint_count"], row["available_count"]) for row in summary] == [("HR-255", 1, 1, 0)]
        assert [row["product_serial"] for row in machines] == ["E17-01"]
        assert get_db().execute("SELECT COUNT(*) FROM production_machine").fetchone()[0] == 1


def test_test_completion_uses_normal_scan_flow_without_hardware(app):
    with app.app_context():
        with pytest.raises(ValueError, match="找不到報工批次"):
            complete_batch_for_test("missing")
        model_id = create_model("HR-255", "HR255", serial_prefix="E")
        batch_id, job_ids = create_batch(model_id, 2026, 1, 2, "operator")
        assert complete_batch_for_test(batch_id) == 2
        assert all(get_job(job_id)["status"] == "finished" for job_id in job_ids)
        assert [machine["product_serial"] for machine in production_inventory()[1]] == ["E17-01", "E17-02"]


def test_five_axis_enters_inventory_after_combination_finishes(app):
    with app.app_context():
        model_id = create_model("FHR-255CL", "FHR255CL", serial_prefix="F")
        for stage in ("旋", "傾", "尾"):
            batch_id, _ = create_batch(model_id, 2026, 1, 1, "operator", stage)
            ensure_barcodes(batch_id)
            payloads = {row["barcode_type"]: row["payload"] for row in get_db().execute("SELECT barcode_type,payload FROM barcode_record WHERE batch_id=?", (batch_id,)).fetchall()}
            scan(payloads["START"])
            scan(payloads["FINISH"])
        assert production_inventory()[1] == []
        batch_id, _ = create_batch(model_id, 2026, 1, 1, "operator", "組")
        ensure_barcodes(batch_id)
        payloads = {row["barcode_type"]: row["payload"] for row in get_db().execute("SELECT barcode_type,payload FROM barcode_record WHERE batch_id=?", (batch_id,)).fetchall()}
        scan(payloads["START"])
        scan(payloads["FINISH"])
        summary, machines = production_inventory()
        assert summary[0]["completed_count"] == 1
        assert [row["product_serial"] for row in machines] == ["F17-01"]


def test_restart_accepts_same_five_axis_serial_in_four_stages(app, tmp_path):
    with app.app_context():
        model_id = create_model("FHR-255CL", "FHR255CL", serial_prefix="F")
        for stage in ("旋", "傾", "尾", "組"):
            batch_id, _ = create_batch(model_id, 2026, 1, 1, "operator", stage)
            complete_batch_for_test(batch_id)
        assert get_db().execute("SELECT COUNT(*) FROM job_run WHERE product_serial='F17-01'").fetchone()[0] == 4

    reopened = build_app({
        "TESTING": True,
        "DATABASE": app.config["DATABASE"],
        "BACKUP_DIRECTORY": str(tmp_path / "backups"),
        "SECRET_KEY": "test",
    })
    with reopened.app_context():
        db = get_db()
        assert db.execute("SELECT COUNT(*) FROM job_run WHERE product_serial='F17-01'").fetchone()[0] == 4
        indexes = {row["name"] for row in db.execute("PRAGMA index_list(job_run)")}
        assert "uq_job_run_product_serial" not in indexes
        assert {"uq_job_run_product_stage", "uq_job_run_product_serial_standard"} <= indexes
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_production_management_page_shows_inventory(client, app):
    with app.app_context():
        model_id = create_model("HR-255", "HR255", serial_prefix="E")
        batch_id, _ = create_batch(model_id, 2026, 1, 1, "operator")
        ensure_barcodes(batch_id)
        payloads = {row["barcode_type"]: row["payload"] for row in get_db().execute("SELECT barcode_type,payload FROM barcode_record WHERE batch_id=?", (batch_id,)).fetchall()}
        scan(payloads["START"])
        scan(payloads["FINISH"])
        mark_machine_painted(production_inventory()[1][0]["id"], "2026-11-20", "admin")
    page = client.get("/production-management").get_data(as_text=True)
    assert "入庫機台紀錄" in page
    assert "尚未入庫機台" in page
    assert "目前沒有尚未入庫機台。" in page
    assert "噴漆完成登記" in page
    assert "機台號碼" in page
    assert "全部機型" in page
    assert "共 0 台" not in page
    selected_page = client.get(f"/production-management?model_id={model_id}").get_data(as_text=True)
    assert "已入庫、尚未配單" not in selected_page
    assert "HR-255" in selected_page and "1 台" in selected_page
    assert "確認配單" not in selected_page
    assert "選擇需求單" not in selected_page


def test_production_management_shows_all_models_by_default_and_paginates(client, app):
    with app.app_context():
        model_id = create_model("HR-255", "HR255", serial_prefix="E")
        batch_id, _ = create_batch(model_id, 2026, 1, 17, "operator")
        ensure_barcodes(batch_id)
        payloads = {row["barcode_type"]: row["payload"] for row in get_db().execute("SELECT barcode_type,payload FROM barcode_record WHERE batch_id=?", (batch_id,)).fetchall()}
        scan(payloads["START"])
        scan(payloads["FINISH"])
        for machine in production_inventory()[1]:
            mark_machine_painted(machine["id"], "2026-11-30", "admin")
    first = client.get("/production-management").get_data(as_text=True)
    second = client.get("/production-management?page=2").get_data(as_text=True)
    assert "E17-01" in first and "E17-15" in first and "E17-16" not in first
    assert "E17-16" in second and "E17-17" in second and "E17-15" not in second


def test_production_management_lists_finished_machines_waiting_for_paint(client, app):
    with app.app_context():
        model_id = create_model("HR-255", "HR255", serial_prefix="E")
        batch_id, _ = create_batch(model_id, 2026, 1, 1, "operator")
        ensure_barcodes(batch_id)
        payloads = {row["barcode_type"]: row["payload"] for row in get_db().execute("SELECT barcode_type,payload FROM barcode_record WHERE batch_id=?", (batch_id,)).fetchall()}
        scan(payloads["START"])
        scan(payloads["FINISH"])
    page = client.get("/production-management").get_data(as_text=True)
    assert "尚未入庫機台" in page
    assert "E17-01" in page
    assert "operator" in page


def test_paint_completion_can_be_registered_by_completed_machine_serial(app):
    with app.app_context():
        model_id = create_model("HR-255", "HR255", serial_prefix="E")
        batch_id, _ = create_batch(model_id, 2026, 1, 1, "operator")
        ensure_barcodes(batch_id)
        payloads = {row["barcode_type"]: row["payload"] for row in get_db().execute("SELECT barcode_type,payload FROM barcode_record WHERE batch_id=?", (batch_id,)).fetchall()}
        scan(payloads["START"])
        scan(payloads["FINISH"])
        machine = mark_machine_painted_by_serial("e17-01", "2026-11-19", "admin")
        assert machine["model_id"] == model_id
        assert production_inventory()[1][0]["painted_at"] == "2026-11-19"
        with pytest.raises(ValueError, match="已登記噴漆完成"):
            mark_machine_painted_by_serial("E17-01", "2026-11-19", "admin")
        with pytest.raises(ValueError, match="找不到已完成組裝"):
            mark_machine_painted_by_serial("E17-99", "2026-11-19", "admin")


def test_paint_completion_route_registers_machine_by_serial(client, app):
    with app.app_context():
        model_id = create_model("HR-255", "HR255", serial_prefix="E")
        batch_id, _ = create_batch(model_id, 2026, 1, 1, "operator")
        ensure_barcodes(batch_id)
        payloads = {row["barcode_type"]: row["payload"] for row in get_db().execute("SELECT barcode_type,payload FROM barcode_record WHERE batch_id=?", (batch_id,)).fetchall()}
        scan(payloads["START"])
        scan(payloads["FINISH"])
    response = client.post("/production-management/paint-complete", data={"product_serial": "E17-01", "painted_at": "2026-11-19"}, follow_redirects=True)
    assert response.status_code == 200
    assert "E17-01（HR-255）已登記噴漆完成並入庫" in response.get_data(as_text=True)
    with app.app_context():
        assert production_inventory()[1][0]["painted_at"] == "2026-11-19"


def test_inventory_machine_note_is_saved_and_shown_when_assigning(client, app):
    with app.app_context():
        model_id = create_model("HR-255", "HR255", serial_prefix="E")
        batch_id, _ = create_batch(model_id, 2026, 1, 1, "operator")
        ensure_barcodes(batch_id)
        payloads = {row["barcode_type"]: row["payload"] for row in get_db().execute("SELECT barcode_type,payload FROM barcode_record WHERE batch_id=?", (batch_id,)).fetchall()}
        scan(payloads["START"])
        scan(payloads["FINISH"])
        machine_id = production_inventory()[1][0]["id"]
        mark_machine_painted(machine_id, "2026-11-19", "admin")
        order_id = create_sales_order("SO-NOTE", "", "admin", [(model_id, 1)])
    response = client.post(f"/production-management/machines/{machine_id}/note", data={"note": "高度精度待確認", "model_id": model_id}, follow_redirects=True)
    assert response.status_code == 200
    assert "機台備註已儲存" in response.get_data(as_text=True)
    with app.app_context():
        assert production_inventory(model_id)[1][0]["note"] == "高度精度待確認"
    assignment_page = client.get(f"/orders/{order_id}/assignment").get_data(as_text=True)
    assert "備註：高度精度待確認" in assignment_page


def test_order_assignment_page_can_assign_multiple_inventory_machines(client, app):
    with app.app_context():
        model_id = create_model("HR-255", "HR255", serial_prefix="E")
        batch_id, _ = create_batch(model_id, 2026, 1, 2, "operator")
        ensure_barcodes(batch_id)
        payloads = {row["barcode_type"]: row["payload"] for row in get_db().execute("SELECT barcode_type,payload FROM barcode_record WHERE batch_id=?", (batch_id,)).fetchall()}
        scan(payloads["START"])
        scan(payloads["FINISH"])
        machines = production_inventory()[1]
        for machine in machines:
            mark_machine_painted(machine["id"], "2026-11-19", "admin")
        order_id = create_sales_order("SO-BATCH", "", "admin", [(model_id, 2)])
        line_id = get_db().execute("SELECT id FROM sales_order_line WHERE order_id=?", (order_id,)).fetchone()[0]
        machine_ids = [str(machine["id"]) for machine in machines]
    page = client.get(f"/orders/{order_id}/assignment")
    assert page.status_code == 200
    page_text = page.get_data(as_text=True)
    assert "可用庫存 2 台" in page_text
    assert "自動配單" in page_text and "確認自動配單" in page_text
    response = client.post(f"/orders/{order_id}/lines/{line_id}/assign", data={"machine_id": machine_ids}, follow_redirects=True)
    assert response.status_code == 200
    assert "已將 2 台 HR-255 機台配給需求單 SO-BATCH" in response.get_data(as_text=True)
    with app.app_context():
        assert production_inventory()[0][0]["assigned_count"] == 2


def test_order_page_only_lists_lines_that_still_need_assignment(client, app):
    with app.app_context():
        model_id = create_model("HR-255", "HR255", serial_prefix="E")
        batch_id, _ = create_batch(model_id, 2026, 1, 1, "operator")
        ensure_barcodes(batch_id)
        payloads = {row["barcode_type"]: row["payload"] for row in get_db().execute("SELECT barcode_type,payload FROM barcode_record WHERE batch_id=?", (batch_id,)).fetchall()}
        scan(payloads["START"])
        scan(payloads["FINISH"])
        machine = production_inventory()[1][0]
        mark_machine_painted(machine["id"], "2026-11-19", "admin")
        order_id = create_sales_order("SO-DONE", "", "admin", [(model_id, 1)])
        line_id = get_db().execute("SELECT id FROM sales_order_line WHERE order_id=?", (order_id,)).fetchone()[0]
        assign_machine(machine["id"], line_id, "admin")
        assert list_order_lines(unassigned_only=True) == []
    page = client.get("/orders").get_data(as_text=True)
    assert "目前沒有待配訂單。" in page
    completed_page = client.get("/orders?view=completed").get_data(as_text=True)
    assert "SO-DONE" in completed_page and "已配完" in completed_page


def test_order_assignment_unassignment_and_reassignment_keep_serial_history(app):
    with app.app_context():
        model_id = create_model("HR-255", "HR255", serial_prefix="E")
        batch_id, _ = create_batch(model_id, 2026, 1, 1, "operator")
        ensure_barcodes(batch_id)
        payloads = {row["barcode_type"]: row["payload"] for row in get_db().execute("SELECT barcode_type,payload FROM barcode_record WHERE batch_id=?", (batch_id,)).fetchall()}
        scan(payloads["START"])
        scan(payloads["FINISH"])
        machine_id = production_inventory()[1][0]["id"]
        mark_machine_painted(machine_id, "2026-11-19", "admin")
        first_order = create_sales_order("SO-001", "", "admin")
        add_sales_order_line(first_order, model_id, 1, "admin")
        first_line = get_db().execute("SELECT id FROM sales_order_line WHERE order_id=?", (first_order,)).fetchone()[0]
        first_assignment = assign_machine(machine_id, first_line, "admin")
        assert production_inventory()[0][0]["available_count"] == 0
        unassign_machine(first_assignment, "admin", "急單改配")
        assert production_inventory()[0][0]["available_count"] == 1
        second_order = create_sales_order("SO-002", "", "admin")
        add_sales_order_line(second_order, model_id, 1, "admin")
        second_line = get_db().execute("SELECT id FROM sales_order_line WHERE order_id=?", (second_order,)).fetchone()[0]
        active_assignment = assign_machine(machine_id, first_line, "admin")
        reassign_machine(active_assignment, second_line, "admin")
        current = production_inventory()[1][0]
        assert current["order_no"] == "SO-002"
        history = get_db().execute("SELECT unassigned_at FROM machine_assignment WHERE machine_id=? ORDER BY id", (machine_id,)).fetchall()
        assert len(history) == 3 and history[0]["unassigned_at"] and history[1]["unassigned_at"] and history[2]["unassigned_at"] is None


def test_order_page_supports_multiple_models(client, app):
    with app.app_context():
        first_model = create_model("HR-255", "HR255", serial_prefix="E")
        second_model = create_model("AR-210", "AR210", serial_prefix="C")
    assert client.post("/orders", data={"order_no": "SO-MULTI"}).status_code == 302
    with app.app_context():
        order_id = get_db().execute("SELECT id FROM sales_order WHERE order_no='SO-MULTI'").fetchone()[0]
    client.post(f"/orders/{order_id}/lines", data={"model_id": first_model, "required_qty": 2})
    client.post(f"/orders/{order_id}/lines", data={"model_id": second_model, "required_qty": 3})
    page = client.get("/orders").get_data(as_text=True)
    assert "SO-MULTI" in page and "HR-255" in page and "AR-210" in page


def test_order_creation_accepts_multiple_model_lines_at_once(client, app):
    with app.app_context():
        first_model = create_model("HR-255", "HR255", serial_prefix="E")
        second_model = create_model("AR-210", "AR210", serial_prefix="C")
    response = client.post("/orders", data={
        "order_no": "SO-AT-ONCE",
        "model_id": [str(first_model), str(second_model), ""],
        "required_qty": ["2", "3", ""],
    })
    assert response.status_code == 302
    with app.app_context():
        lines = get_db().execute("SELECT model_id,required_qty FROM sales_order_line JOIN sales_order ON sales_order.id=sales_order_line.order_id WHERE sales_order.order_no='SO-AT-ONCE' ORDER BY model_id").fetchall()
        assert [(row["model_id"], row["required_qty"]) for row in lines] == sorted([(first_model, 2), (second_model, 3)])


def test_order_creation_stores_customer_and_expected_ship_date(client, app):
    with app.app_context():
        model_id = create_model("HR-255", "HR255", serial_prefix="E")
    response = client.post("/orders", data={
        "order_no": "SO-HEADER",
        "customer_name": "大明公司",
        "expected_ship_date": "2026-12-05",
        "model_id": [str(model_id)],
        "required_qty": ["1"],
    })
    assert response.status_code == 302
    with app.app_context():
        order = get_db().execute("SELECT customer_name,expected_ship_date FROM sales_order WHERE order_no='SO-HEADER'").fetchone()
        assert tuple(order) == ("大明公司", "2026-12-05")


def test_order_edit_updates_header_and_an_unassigned_model_line(client, app):
    with app.app_context():
        first_model = create_model("HR-255", "HR255", serial_prefix="E")
        second_model = create_model("AR-210", "AR210", serial_prefix="C")
        order_id = create_sales_order("SO-EDIT", "", "admin", [(first_model, 2)])
        line_id = get_db().execute("SELECT id FROM sales_order_line WHERE order_id=?", (order_id,)).fetchone()[0]
    assert client.post(f"/orders/{order_id}/update", data={"order_no": "SO-EDIT-NEW", "customer_name": "新客戶", "expected_ship_date": "2026-12-25"}).status_code == 302
    assert client.post(f"/orders/{order_id}/lines/{line_id}/update", data={"model_id": str(second_model), "required_qty": "3"}).status_code == 302
    with app.app_context():
        order = get_db().execute("SELECT order_no,customer_name,expected_ship_date FROM sales_order WHERE id=?", (order_id,)).fetchone()
        line = get_db().execute("SELECT model_id,required_qty FROM sales_order_line WHERE id=?", (line_id,)).fetchone()
        assert tuple(order) == ("SO-EDIT-NEW", "新客戶", "2026-12-25")
        assert tuple(line) == (second_model, 3)


def test_order_cancel_releases_assigned_machines_and_hides_order(client, app):
    with app.app_context():
        model_id = create_model("HR-255", "HR255", serial_prefix="E")
        batch_id, _ = create_batch(model_id, 2026, 1, 1, "operator")
        ensure_barcodes(batch_id)
        payloads = {row["barcode_type"]: row["payload"] for row in get_db().execute("SELECT barcode_type,payload FROM barcode_record WHERE batch_id=?", (batch_id,)).fetchall()}
        scan(payloads["START"])
        scan(payloads["FINISH"])
        machine = production_inventory()[1][0]
        mark_machine_painted(machine["id"], "2026-11-20", "admin")
        order_id = create_sales_order("SO-CANCEL", "", "admin", [(model_id, 1)])
        line_id = get_db().execute("SELECT id FROM sales_order_line WHERE order_id=?", (order_id,)).fetchone()[0]
        assign_machine(machine["id"], line_id, "admin")
    response = client.post(f"/orders/{order_id}/cancel", follow_redirects=True)
    assert response.status_code == 200
    assert "訂單已取消；已配機台已退回可用庫存" in response.get_data(as_text=True)
    with app.app_context():
        assert get_db().execute("SELECT is_active FROM sales_order WHERE id=?", (order_id,)).fetchone()[0] == 0
        assert production_inventory()[0][0]["available_count"] == 1


def test_order_delete_removes_order_history_and_releases_assigned_machines(client, app):
    with app.app_context():
        model_id = create_model("HR-255", "HR255", serial_prefix="E")
        batch_id, _ = create_batch(model_id, 2026, 1, 1, "operator")
        ensure_barcodes(batch_id)
        payloads = {row["barcode_type"]: row["payload"] for row in get_db().execute("SELECT barcode_type,payload FROM barcode_record WHERE batch_id=?", (batch_id,)).fetchall()}
        scan(payloads["START"])
        scan(payloads["FINISH"])
        machine = production_inventory()[1][0]
        mark_machine_painted(machine["id"], "2026-11-20", "admin")
        order_id = create_sales_order("SO-DELETE", "", "admin", [(model_id, 1)])
        line_id = get_db().execute("SELECT id FROM sales_order_line WHERE order_id=?", (order_id,)).fetchone()[0]
        assign_machine(machine["id"], line_id, "admin")
    response = client.post(f"/orders/{order_id}/delete", follow_redirects=True)
    assert response.status_code == 200
    assert "訂單已永久刪除；已配機台已退回可用庫存" in response.get_data(as_text=True)
    with app.app_context():
        assert get_db().execute("SELECT 1 FROM sales_order WHERE id=?", (order_id,)).fetchone() is None
        assert get_db().execute("SELECT 1 FROM sales_order_line WHERE order_id=?", (order_id,)).fetchone() is None
        assert get_db().execute("SELECT COUNT(*) FROM machine_assignment WHERE order_line_id=?", (line_id,)).fetchone()[0] == 0
        assert production_inventory()[0][0]["available_count"] == 1


def test_delete_completed_batch_removes_its_machine_and_assignment_records(app, tmp_path):
    with app.app_context():
        model_id = create_model("HR-255", "HR255", serial_prefix="E")
        batch_id, _ = create_batch(model_id, 2026, 1, 1, "operator")
        ensure_barcodes(batch_id)
        payloads = {row["barcode_type"]: row["payload"] for row in get_db().execute("SELECT barcode_type,payload FROM barcode_record WHERE batch_id=?", (batch_id,)).fetchall()}
        assert scan(payloads["START"])["result"] == "success"
        assert scan(payloads["FINISH"])["result"] == "success"
        machine = production_inventory()[1][0]
        mark_machine_painted(machine["id"], "2026-12-17", "admin")
        order_id = create_sales_order("SO-TEST-BATCH", "", "admin", [(model_id, 1)])
        line_id = get_db().execute("SELECT id FROM sales_order_line WHERE order_id=?", (order_id,)).fetchone()[0]
        assign_machine(machine["id"], line_id, "admin")

        delete_batch(batch_id, batch_id, "刪除", tmp_path / "backups")

        db = get_db()
        assert db.execute("SELECT COUNT(*) FROM production_batch WHERE batch_id=?", (batch_id,)).fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM production_machine").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM machine_assignment").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM sales_order WHERE id=?", (order_id,)).fetchone()[0] == 1
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_paint_completion_creates_stock_then_assignment_can_be_cancelled(app):
    with app.app_context():
        model_id = create_model("HR-255", "HR255", serial_prefix="E")
        batch_id, _ = create_batch(model_id, 2026, 1, 1, "operator")
        ensure_barcodes(batch_id)
        payloads = {row["barcode_type"]: row["payload"] for row in get_db().execute("SELECT barcode_type,payload FROM barcode_record WHERE batch_id=?", (batch_id,)).fetchall()}
        scan(payloads["START"])
        scan(payloads["FINISH"])
        machine_id = production_inventory()[1][0]["id"]
        order_id = create_sales_order("SO-PAINT", "", "admin", [(model_id, 1)])
        line_id = get_db().execute("SELECT id FROM sales_order_line WHERE order_id=?", (order_id,)).fetchone()[0]
        mark_machine_painted(machine_id, "2026-11-19", "admin")
        summary, machines = production_inventory()
        assert summary[0]["pending_paint_count"] == 0
        assert summary[0]["available_count"] == 1 and summary[0]["assigned_count"] == 0 and summary[0]["painted_count"] == 1
        assert machines[0]["painted_at"] == "2026-11-19"
        assignment_id = assign_machine(machine_id, line_id, "admin")
        assert production_inventory()[0][0]["available_count"] == 0
        unassign_machine(assignment_id, "admin", "cancelled")
        assert production_inventory()[0][0]["available_count"] == 1


def test_unpainted_machine_cannot_be_assigned(app):
    with app.app_context():
        model_id = create_model("HR-255", "HR255", serial_prefix="E")
        batch_id, _ = create_batch(model_id, 2026, 1, 1, "operator")
        ensure_barcodes(batch_id)
        payloads = {row["barcode_type"]: row["payload"] for row in get_db().execute("SELECT barcode_type,payload FROM barcode_record WHERE batch_id=?", (batch_id,)).fetchall()}
        scan(payloads["START"])
        scan(payloads["FINISH"])
        machine_id = production_inventory()[1][0]["id"]
        order_id = create_sales_order("SO-BLOCKED", "", "admin", [(model_id, 1)])
        line_id = get_db().execute("SELECT id FROM sales_order_line WHERE order_id=?", (order_id,)).fetchone()[0]
        with pytest.raises(ValueError):
            assign_machine(machine_id, line_id, "admin")


def test_machine_master_is_not_part_of_new_product_flow(client, app):
    with app.app_context():
        model_id = create_model("HR-255", "HR255")

    home = client.get("/assembly/overview")
    assert home.status_code == 200
    assert "機台主檔" not in home.get_data(as_text=True)

    form = client.get(f"/jobs/new?model_id={model_id}")
    assert form.status_code == 200
    assert "機台主檔" not in form.get_data(as_text=True)

    legacy_link = client.get("/machines")
    assert legacy_link.status_code == 302
    assert legacy_link.headers["Location"].endswith("/jobs/new")


def test_settings_hide_legacy_machine_semantics(client):
    page = client.get("/settings")
    assert page.status_code == 200
    text = page.get_data(as_text=True)
    assert "舊機台編號語意" not in text
    assert "number_semantics" not in text
    assert "安全還原" in text


def test_old_admin_password_is_removed(app):
    visitor = app.test_client()
    assert visitor.get("/reports").status_code == 200
    assert visitor.get("/settings").status_code == 200
    assert visitor.get("/unlock").status_code == 404
    assert "更改管理密碼" not in visitor.get("/settings").get_data(as_text=True)
    with app.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM app_settings WHERE key LIKE 'access_password_%'").fetchone()[0] == 0


def test_assignment_and_center_height_require_separate_password(app):
    locked = app.test_client()
    assert locked.get("/assembly").status_code == 200
    for path in ("/assignment", "/orders", "/production-management", "/center-height"):
        response = locked.get(path)
        assert response.status_code == 302
        assert response.headers["Location"].startswith("/workflow/unlock?next=")
    assert locked.post("/center-height", data={"product_serial": "A17-01", "center_height": "190"}).status_code == 302
    wrong = locked.post("/workflow/unlock", data={"password": "wrong", "next": "/assignment"})
    assert wrong.status_code == 200
    assert "密碼錯誤" in wrong.get_data(as_text=True)
    assert locked.get("/assignment").status_code == 302
    unlocked = locked.post("/workflow/unlock", data={"password": "12345", "next": "/assignment"})
    assert unlocked.headers["Location"] == "/assignment"
    assert locked.get("/assignment").status_code == 200
    assert locked.get("/center-height").status_code == 200
    locked.get("/")
    assert locked.get("/assignment").status_code == 302


def test_all_assignment_and_center_height_routes_are_password_protected(app):
    from app.routes import WORKFLOW_ENDPOINTS

    protected_prefixes = ("/assignment", "/orders", "/production-management", "/center-height", "/tailstock-pairing", "/completed-assignments")
    for rule in app.url_map.iter_rules():
        if rule.rule.startswith(protected_prefixes):
            assert rule.endpoint in WORKFLOW_ENDPOINTS, rule.rule


def test_scan_has_independent_page(client, app):
    response = client.get("/scan")
    assert response.status_code == 200
    text = response.get_data(as_text=True)
    assert "<h1>報工掃描</h1>" in text
    assert 'id="scan-form"' in text
    assert 'name="operator_name"' not in text
    assert "等待掃描" in text

    model_id, _ = setup_data(app)
    with app.app_context():
        batch_id, _ = create_batch(model_id, 2026, 1, 1, "operator")
        ensure_barcodes(batch_id)
        payload = get_db().execute("SELECT payload FROM barcode_record WHERE batch_id=? AND barcode_type='START'", (batch_id,)).fetchone()["payload"]
    scanned = client.post("/scan", data={"payload": payload})
    assert scanned.status_code == 200
    scanned_text = scanned.get_data(as_text=True)
    assert "success" in scanned_text
    assert f"掃描內容：<code>{payload}</code>" in scanned_text


def test_job_create_invalid_manual_selection_does_not_create_partial_batch(client, app):
    model_id, _ = setup_data(app)
    response = client.post("/jobs", data={
        "model_id": str(model_id),
        "manufacturing_year": "2026",
        "starting_number": "1",
        "ending_number": "0",
        "operator_name": "operator",
    })
    assert response.status_code == 302
    with app.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM production_batch").fetchone()[0] == 0
        assert get_db().execute("SELECT COUNT(*) FROM job_run").fetchone()[0] == 0


def test_product_serial_duplicate_is_rejected_without_partial_batch(app):
    model_id, _ = setup_data(app)
    with app.app_context():
        create_batch(model_id, 2026, 10, 2, "operator")
        with pytest.raises(ValueError, match="製號已存在"):
            create_batch(model_id, 2026, 11, 2, "operator")
        assert get_db().execute("SELECT COUNT(*) FROM production_batch").fetchone()[0] == 1
        assert get_db().execute("SELECT COUNT(*) FROM job_run").fetchone()[0] == 2


def test_model_prefix_mapping_and_year_marker(app):
    with app.app_context():
        examples = (("HR-255", "HR255", "E"), ("RC-255", "RC255", "ER"), ("AR-210", "AR210", "C"), ("RC-210", "RC210", "CR"))
        for name, code, prefix in examples:
            model_id = create_model(name, code)
            batch_id, _ = create_batch(model_id, 2026, 1, 1, "operator")
            assert get_db().execute("SELECT product_serial FROM job_run WHERE batch_id=?", (batch_id,)).fetchone()[0] == f"{prefix}17-01"


def test_serial_prefixes_are_stored_and_issued_in_title_case(app):
    with app.app_context():
        ss_model = create_model("SS-TEST", "SSTEST", serial_prefix="SS")
        as_model = create_model("AS-TEST", "ASTEST", serial_prefix="AS")
        assert get_db().execute("SELECT serial_prefix FROM model_master WHERE id=?", (ss_model,)).fetchone()[0] == "Ss"
        assert get_db().execute("SELECT serial_prefix FROM model_master WHERE id=?", (as_model,)).fetchone()[0] == "As"
        er_model = create_model("ER-TEST", "ERTEST", serial_prefix="ER")
        assert get_db().execute("SELECT serial_prefix FROM model_master WHERE id=?", (er_model,)).fetchone()[0] == "ER"
        batch_id, _ = create_batch(ss_model, 2026, 1, 1, "operator")
        assert get_db().execute("SELECT product_serial FROM job_run WHERE batch_id=?", (batch_id,)).fetchone()[0] == "Ss17-01"


def test_report_filter_print_and_export_use_product_serial(client, app, tmp_path):
    from app.services import export_xlsx, query_report
    from openpyxl import load_workbook

    model_id, _ = setup_data(app)
    with app.app_context():
        batch_id, _ = create_batch(model_id, 2026, 10, 2, "operator")
        ensure_barcodes(batch_id)
        rows = query_report({"machine_no": "E17-11"})
        assert len(rows) == 1 and rows[0]["product_serial"] == "E17-11"
        output = tmp_path / "report.xlsx"
        export_xlsx(query_report({}), output)
        workbook = load_workbook(output, read_only=True)
        assert workbook.sheetnames == ["明細", "員工統計"]
        assert [cell.value for cell in workbook["明細"][1]] == ["機型", "製號", "組裝階段", "狀態", "開始時間", "結束時間", "時長", "組裝人員"]
        assert workbook["明細"]["B2"].value in {"E17-10", "E17-11"}
        assert [cell.value for cell in workbook["員工統計"][1]] == ["組裝人員", "組裝數量", "已完成", "進行中", "暫停", "未開始", "已取消", "完成率"]
        assert workbook["員工統計"]["A2"].value == "operator"
        assert workbook["員工統計"]["B2"].value == 2

    preview = client.get(f"/batches/{batch_id}/print").get_data(as_text=True)
    assert '<strong>HR-255</strong>' in preview
    assert 'class="thermal-details"' in preview
    assert "E17-10~E17-11" in preview
    assert '<span class="thermal-count">2台</span>' in preview
    assert '<span class="thermal-worker">operator</span>' in preview
    assert preview.index('<strong>HR-255</strong>') < preview.index('<span class="thermal-count">2台</span>') < preview.index('class="thermal-details"')
    assert preview.count('class="barcode-card"') == 2
    assert "開始" in preview and "結束" in preview
    assert preview.index("<h3>開始</h3>") < preview.index("<h3>結束</h3>")
    assert "製作年份" not in preview

    report = client.get("/reports?model_name=HR-255").get_data(as_text=True)
    assert "<td>HR-255</td>" in report
    assert "<td>HR-255（HR255）</td>" not in report
    assert "組裝階段" in report
    assert "機型名稱" in report


def test_report_shows_five_axis_assembly_stage(client, app, tmp_path):
    from app.services import export_xlsx, query_report
    from openpyxl import load_workbook

    with app.app_context():
        model_id = create_model("FHR-255CL", "FHR255CL", serial_prefix="F")
        batch_id, _ = create_batch(model_id, 2026, 1, 1, "operator", "傾")
        rows = query_report({"model_name": "FHR-255CL"})
        assert rows[0]["assembly_stage"] == "傾"
        output = tmp_path / "five-axis-report.xlsx"
        export_xlsx(rows, output)
        workbook = load_workbook(output, read_only=True)
        assert workbook["明細"]["C2"].value == "傾斜軸"

    report = client.get("/reports?model_name=FHR-255CL").get_data(as_text=True)
    assert "傾斜軸" in report
    assert "FHR-255CL" in report


def test_recent_batches_reprint_reuses_original_batch_and_barcodes(client, app):
    model_id, _ = setup_data(app)
    with app.app_context():
        batch_id, _ = create_batch(model_id, 2026, 10, 2, "operator")
        ensure_barcodes(batch_id)
        batch_no = get_db().execute("SELECT batch_no FROM production_batch WHERE batch_id=?", (batch_id,)).fetchone()[0]
        original_records = get_db().execute("SELECT barcode_type,payload FROM barcode_record WHERE batch_id=? ORDER BY barcode_type", (batch_id,)).fetchall()

    recent = client.get("/batches/recent")
    assert recent.status_code == 200
    recent_text = recent.get_data(as_text=True)
    assert "最近批次" in recent_text
    assert "HR-255" in recent_text
    assert "E17-10~E17-11" in recent_text
    assert batch_no not in recent_text
    assert f"/batches/{batch_id}/print" in recent_text

    reprint = client.get(f"/batches/{batch_id}/print")
    assert reprint.status_code == 200
    with app.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM production_batch").fetchone()[0] == 1
        assert get_db().execute("SELECT COUNT(*) FROM job_run WHERE batch_id=?", (batch_id,)).fetchone()[0] == 2
        repeated_records = get_db().execute("SELECT barcode_type,payload FROM barcode_record WHERE batch_id=? ORDER BY barcode_type", (batch_id,)).fetchall()
        assert [(row["barcode_type"], row["payload"]) for row in repeated_records] == [(row["barcode_type"], row["payload"]) for row in original_records]


def test_recent_batch_can_be_deleted_after_backup_and_confirmation(client, app):
    model_id, _ = setup_data(app)
    with app.app_context():
        batch_id, _ = create_batch(model_id, 2026, 10, 2, "operator")
        ensure_barcodes(batch_id)
        start = get_db().execute("SELECT payload FROM barcode_record WHERE batch_id=? AND barcode_type='START'", (batch_id,)).fetchone()["payload"]
        assert scan(start)["result"] == "success"

    recent = client.get("/batches/recent")
    assert f"/batches/{batch_id}/delete" in recent.get_data(as_text=True)
    with client.session_transaction() as session:
        token = session["batch_delete_token"]

    assert client.post(f"/batches/{batch_id}/delete", data={"expected_batch_id": batch_id, "confirmation": "刪除"}).status_code == 302
    with app.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM production_batch WHERE batch_id=?", (batch_id,)).fetchone()[0] == 1

    response = client.post(f"/batches/{batch_id}/delete", data={
        "csrf_token": token,
        "expected_batch_id": batch_id,
        "confirmation": "刪除",
    })
    assert response.status_code == 302
    with app.app_context():
        db = get_db()
        assert db.execute("SELECT COUNT(*) FROM production_batch WHERE batch_id=?", (batch_id,)).fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM job_run WHERE batch_id=?", (batch_id,)).fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM barcode_record WHERE batch_id=?", (batch_id,)).fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM scan_event").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM audit_log WHERE action='delete' AND entity_type='production_batch' AND entity_id=?", (batch_id,)).fetchone()[0] == 1

    backups = list(Path(app.config["BACKUP_DIRECTORY"]).glob("intjr_backup_*.db"))
    assert len(backups) == 1
    assert verify_sqlite_backup(backups[0]) == backups[0]
    with sqlite3.connect(backups[0]) as original:
        assert original.execute("SELECT COUNT(*) FROM production_batch WHERE batch_id=?", (batch_id,)).fetchone()[0] == 1


def test_long_model_prints_compact_quantity_on_first_line(client, app):
    with app.app_context():
        model_id = create_model("FHR-400C-540-HR400B-FA", "FHR400C540HR400BFA", serial_prefix="F")
        batch_id, _ = create_batch(model_id, 2026, 1, 10, "王小明", "旋")
        ensure_barcodes(batch_id)

    preview = client.get(f"/batches/{batch_id}/print").get_data(as_text=True)
    assert '<div class="thermal-model-line">' in preview
    assert '<strong>FHR-400C-540-HR400B-FA</strong>' in preview
    assert '<span class="thermal-count">10台</span>' in preview
    assert preview.index('<strong>FHR-400C-540-HR400B-FA</strong>') < preview.index('<span class="thermal-count">10台</span>') < preview.index('class="thermal-details"')
    assert '<span class="thermal-worker">王小明</span>' in preview


def test_model_form_uses_name_without_separate_code(client, app):
    form = client.get("/models").get_data(as_text=True)
    assert 'name="model_code"' not in form
    assert "名稱（代碼）" not in form

    response = client.post("/models", data={"model_name": "AR-210", "serial_prefix": "C", "description": "test"})
    assert response.status_code == 200
    with app.app_context():
        model = get_db().execute("SELECT * FROM model_master WHERE model_name='AR-210'").fetchone()
        assert model["model_code"] == "AR-210"
        batch_id, _ = create_batch(model["id"], 2026, 1, 1, "operator")
        assert get_db().execute("SELECT product_serial FROM job_run WHERE batch_id=?", (batch_id,)).fetchone()[0] == "C17-01"

    report = client.get("/reports?model_name=AR-210").get_data(as_text=True)
    assert "<td>AR-210</td>" in report
    assert "C17-01" in report
    client.post("/models", data={"model_name": "AR-210", "serial_prefix": "C"})
    with app.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM model_master").fetchone()[0] == 1


def test_renaming_legacy_model_keeps_code_and_existing_report_snapshot(client, app):
    with app.app_context():
        model_id = create_model("HR-255", "HR255")
        create_batch(model_id, 2026, 1, 1, "operator")

    response = client.post(f"/models/{model_id}/update", data={"model_name": "HR-255A", "serial_prefix": "E", "is_active": "1"})
    assert response.status_code == 302
    with app.app_context():
        model = get_db().execute("SELECT model_name,model_code FROM model_master WHERE id=?", (model_id,)).fetchone()
        assert (model["model_name"], model["model_code"]) == ("HR-255A", "HR255")
        old = get_db().execute("SELECT model_name_snapshot,model_code_snapshot FROM job_run").fetchone()
        assert (old["model_name_snapshot"], old["model_code_snapshot"]) == ("HR-255", "HR255")
    assert "<td>HR-255</td>" in client.get("/reports?model_name=HR-255").get_data(as_text=True)
    assert "<td>HR-255</td>" in client.get("/reports?model_code=HR255").get_data(as_text=True)


def test_unused_model_can_be_deleted_after_backup_and_confirmation(client, app):
    with app.app_context():
        model_id = create_model("AR-210", serial_prefix="C")

    page = client.get("/models").get_data(as_text=True)
    assert f'/models/{model_id}/delete' in page
    with client.session_transaction() as session:
        token = session["model_delete_token"]

    for data in (
        {"expected_name": "AR-210"},
        {"csrf_token": token, "expected_name": "other"},
    ):
        assert client.post(f"/models/{model_id}/delete", data=data).status_code == 302
    with app.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM model_master").fetchone()[0] == 1
    assert list(Path(app.config["BACKUP_DIRECTORY"]).glob("intjr_backup_*.db")) == []

    response = client.post(f"/models/{model_id}/delete", data={"csrf_token": token, "expected_name": "AR-210"})
    assert response.status_code == 302
    with app.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM model_master").fetchone()[0] == 0
        assert get_db().execute("SELECT COUNT(*) FROM audit_log WHERE action='delete' AND entity_type='model_master'").fetchone()[0] == 1
    backups = list(Path(app.config["BACKUP_DIRECTORY"]).glob("intjr_backup_*.db"))
    assert len(backups) == 1
    assert verify_sqlite_backup(backups[0]) == backups[0]
    with sqlite3.connect(backups[0]) as original:
        assert original.execute("SELECT model_name FROM model_master").fetchone()[0] == "AR-210"


def test_model_with_jobs_or_legacy_machines_cannot_be_deleted(client, app):
    with app.app_context():
        used_id = create_model("HR-255", "HR255")
        create_batch(used_id, 2026, 1, 1, "operator")
        legacy_id = create_model("AR-210", "AR210")
        create_machine_range(legacy_id, "C", 1, 1, 2)

    client.get("/models")
    with client.session_transaction() as session:
        token = session["model_delete_token"]
    for model_id, name in ((used_id, "HR-255"), (legacy_id, "AR-210")):
        response = client.post(f"/models/{model_id}/delete", data={"csrf_token": token, "expected_name": name}, follow_redirects=True)
        assert "請改用停用" in response.get_data(as_text=True)
    with app.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM model_master").fetchone()[0] == 2
        assert get_db().execute("SELECT COUNT(*) FROM job_run").fetchone()[0] == 1
        assert get_db().execute("SELECT COUNT(*) FROM machine_master").fetchone()[0] == 1
    assert list(Path(app.config["BACKUP_DIRECTORY"]).glob("intjr_backup_*.db")) == []


def test_model_delete_aborts_when_backup_fails(client, app, monkeypatch):
    with app.app_context():
        model_id = create_model("AR-210", serial_prefix="C")
    client.get("/models")
    with client.session_transaction() as session:
        token = session["model_delete_token"]

    def fail_backup(_target_dir):
        raise OSError("備份磁碟不可用")

    monkeypatch.setattr("app.services.backup_database", fail_backup)
    response = client.post(f"/models/{model_id}/delete", data={"csrf_token": token, "expected_name": "AR-210"}, follow_redirects=True)
    assert "沒有刪除機型" in response.get_data(as_text=True)
    with app.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM model_master").fetchone()[0] == 1
        assert get_db().execute("SELECT COUNT(*) FROM audit_log WHERE action='delete' AND entity_type='model_master'").fetchone()[0] == 0


def test_v3_migration_preserves_legacy_job_and_foreign_keys(tmp_path):
    path = tmp_path / "legacy.db"
    legacy = sqlite3.connect(path)
    legacy.executescript("""
        CREATE TABLE schema_migrations(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL);
        INSERT INTO schema_migrations VALUES(1,'old');
        INSERT INTO schema_migrations VALUES(2,'old');
        CREATE TABLE model_master(id INTEGER PRIMARY KEY, model_name TEXT NOT NULL, model_code TEXT NOT NULL UNIQUE, description TEXT, sort_order INTEGER NOT NULL DEFAULT 0, is_active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE machine_master(id INTEGER PRIMARY KEY, model_id INTEGER NOT NULL REFERENCES model_master(id), display_no TEXT NOT NULL, number_prefix TEXT, number_value INTEGER, number_width INTEGER, number_semantics TEXT NOT NULL DEFAULT 'unknown', is_active INTEGER NOT NULL DEFAULT 1, sort_order INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, UNIQUE(model_id,display_no));
        CREATE TABLE production_batch(id INTEGER PRIMARY KEY, batch_id TEXT NOT NULL UNIQUE, batch_no TEXT NOT NULL UNIQUE, selection_mode TEXT NOT NULL, work_order_no TEXT, product_lot_no TEXT, process_name TEXT, operator_name TEXT NOT NULL, created_at TEXT NOT NULL, cancelled_at TEXT, cancelled_by TEXT);
        CREATE TABLE job_run(id INTEGER PRIMARY KEY, job_run_id TEXT NOT NULL UNIQUE, batch_id TEXT NOT NULL REFERENCES production_batch(batch_id), model_id INTEGER NOT NULL REFERENCES model_master(id), machine_id INTEGER NOT NULL REFERENCES machine_master(id), model_name_snapshot TEXT NOT NULL, model_code_snapshot TEXT NOT NULL, machine_no_snapshot TEXT NOT NULL, number_semantics_snapshot TEXT NOT NULL DEFAULT 'unknown', work_order_no TEXT, product_lot_no TEXT, process_name TEXT, planned_qty INTEGER NOT NULL CHECK(planned_qty>0), actual_qty INTEGER, status TEXT NOT NULL DEFAULT 'created', started_at TEXT, finished_at TEXT, operator_name TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        INSERT INTO model_master VALUES(1,'HR-255','HR255',NULL,0,1,'old','old');
        INSERT INTO machine_master VALUES(1,1,'E-01','E',1,2,'unknown',1,0,'old','old');
        INSERT INTO production_batch VALUES(1,'legacy-batch','B-OLD','manual','WO-OLD',NULL,NULL,'old-user','old',NULL,NULL);
        INSERT INTO job_run VALUES(1,'legacy-job','legacy-batch',1,1,'HR-255','HR255','E-01','unknown','WO-OLD',NULL,NULL,5,3,'finished','start-old','finish-old','old-user','old','old');
    """)
    legacy.commit()
    legacy.close()

    app = build_app({"TESTING": True, "DATABASE": str(path), "BACKUP_DIRECTORY": str(tmp_path / "backups"), "SECRET_KEY": "test"})
    with app.app_context():
        old = get_db().execute("SELECT * FROM job_run WHERE job_run_id='legacy-job'").fetchone()
        assert old["machine_no_snapshot"] == "E-01"
        assert old["planned_qty"] == 5 and old["actual_qty"] == 3
        assert old["product_serial"] is None and old["machine_id"] == 1
        assert get_db().execute("SELECT serial_prefix FROM model_master WHERE id=1").fetchone()[0] == "E"
        assert get_db().execute("PRAGMA foreign_key_check").fetchall() == []
        assert next(row["notnull"] for row in get_db().execute("PRAGMA table_info(job_run)") if row["name"] == "machine_id") == 0
        assert next(row["notnull"] for row in get_db().execute("PRAGMA table_info(job_run)") if row["name"] == "machine_no_snapshot") == 0
        assert get_db().execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 17


def test_center_height_tailstock_pairing_uses_prefixes_and_allows_cross_model_matches(app):
    with app.app_context():
        body_model = create_model("HR-255", "HR255", serial_prefix="E")
        tail_model = create_model("RTA-170", "RTA170", serial_prefix="T")
        machine_ids = []
        for model_id, count in ((body_model, 1), (tail_model, 2)):
            batch_id, _ = create_batch(model_id, 2026, 1, count, "operator")
            ensure_barcodes(batch_id)
            payloads = {row["barcode_type"]: row["payload"] for row in get_db().execute("SELECT barcode_type,payload FROM barcode_record WHERE batch_id=?", (batch_id,)).fetchall()}
            scan(payloads["START"])
            scan(payloads["FINISH"])
            for machine in production_inventory(model_id)[1]:
                mark_machine_painted(machine["id"], "2026-11-26", "admin")
                machine_ids.append(machine["id"])
        order_id = create_sales_order("SO-PAIR", "", "admin", [(body_model, 1), (tail_model, 1)])
        lines = {row["model_id"]: row["id"] for row in get_db().execute("SELECT id,model_id FROM sales_order_line WHERE order_id=?", (order_id,)).fetchall()}
        body_assignment_id = assign_machine(machine_ids[0], lines[body_model], "admin")
        record_center_height_by_serial(get_db().execute("SELECT product_serial FROM production_machine WHERE id=?", (machine_ids[0],)).fetchone()[0], "190.002", "三次元")
        record_center_height_by_serial(get_db().execute("SELECT product_serial FROM production_machine WHERE id=?", (machine_ids[1],)).fetchone()[0], "190.012", "三次元")
        record_center_height_by_serial(get_db().execute("SELECT product_serial FROM production_machine WHERE id=?", (machine_ids[2],)).fetchone()[0], "189.997", "三次元")
        assert is_tailstock_model("RTA-170")
        assert not is_tailstock_model("HR-255")
        body, candidates = get_tailstock_candidates(body_assignment_id)
        assert body["center_height_microns"] == 190002
        assert [candidate["product_serial"] for candidate in candidates] == ["T17-01", "T17-02"]
        assert [candidate["difference_microns"] for candidate in candidates] == [10, 5]
        recommendations = get_order_tailstock_recommendations(order_id)
        assert recommendations[0]["candidates"][0]["product_serial"] == "T17-01"
        client = app.test_client()
        with client.session_transaction() as session:
            session["workflow_unlocked"] = True
        page = client.get(f"/orders/{order_id}/assignment").get_data(as_text=True)
        assert "尾座推薦" in page
        assert "建議尾座" in page and "T17-01" in page
        get_db().commit()
        pair_tailstock(body_assignment_id, candidates[0]["tailstock_machine_id"], "admin")
        pairing = get_db().execute("SELECT * FROM machine_pairing").fetchone()
        assert pairing["height_difference_microns"] == -10
        assert get_db().execute("SELECT COUNT(*) FROM machine_assignment WHERE unassigned_at IS NULL").fetchone()[0] == 2


def test_payload_round_trip_and_idempotent_scan(app):
    model_id, _ = setup_data(app)
    with app.app_context():
        batch_id, job_ids = create_batch(model_id, 2026, 3, 3, "operator")
        ensure_barcodes(batch_id)
        records = get_db().execute("SELECT * FROM barcode_record WHERE batch_id=? ORDER BY barcode_type", (batch_id,)).fetchall()
        assert len(records) == 2
        assert all(len(record["payload"]) == 15 for record in records)
        start = next(record for record in records if record["barcode_type"] == "START")
        finish = next(record for record in records if record["barcode_type"] == "FINISH")
        parsed = parse_payload(start["payload"])
        assert parsed["type"] == "START"
        assert parsed["scope"] == "batch"
        assert scan(start["payload"])["result"] == "success"
        assert scan(start["payload"])["result"] == "duplicate"
        assert scan(finish["payload"])["result"] == "success"
        assert scan(finish["payload"])["result"] == "duplicate"
        assert all(get_job(job_id)["status"] == "finished" and get_job(job_id)["actual_qty"] is None for job_id in job_ids)
        print_preview = app.test_client().get(f"/batches/{batch_id}/print")
        assert print_preview.status_code == 200
        assert print_preview.data.count(b"barcode-card") == 2


def test_finish_before_start_is_rejected(app):
    model_id, _ = setup_data(app)
    with app.app_context():
        batch_id, job_ids = create_batch(model_id, 2026, 1, 1, "operator")
        ensure_barcodes(batch_id)
        finish = get_db().execute("SELECT payload FROM barcode_record WHERE batch_id=? AND barcode_type='FINISH'", (batch_id,)).fetchone()
        assert scan(finish["payload"])["result"] == "invalid"
        assert get_job(job_ids[0])["status"] == "created"


def test_scan_api(client, app):
    model_id, _ = setup_data(app)
    with app.app_context():
        batch_id, job_ids = create_batch(model_id, 2026, 1, 1, "operator")
        ensure_barcodes(batch_id)
        start = get_db().execute("SELECT payload FROM barcode_record WHERE batch_id=? AND barcode_type='START'", (batch_id,)).fetchone()["payload"]
    response = client.post("/api/scan", json={"payload": start})
    assert response.status_code == 200
    assert response.json["result"] == "success"


def test_dashboard_status_cards_and_report_duration(client, app):
    model_id, _ = setup_data(app)
    with app.app_context():
        batch_id, _ = create_batch(model_id, 2026, 1, 1, "operator")
        ensure_barcodes(batch_id)
        start = get_db().execute("SELECT payload FROM barcode_record WHERE batch_id=? AND barcode_type='START'", (batch_id,)).fetchone()["payload"]

        assert status_label("created") == "未完成"
        assert status_label("finished") == "已完成"
        assert format_duration(None, None, "created") == "-"
        assert format_duration("2026-10-16T08:00:00+00:00", "2026-10-17T09:05:06+00:00", "finished") == "01:00:00"
        assert format_datetime("2026-10-19T03:15:20+00:00") == "2026-10-19 11:15:20"

    home = client.get("/assembly/overview")
    assert home.status_code == 200
    assert b"href=\"/reports?status_group=incomplete\"" in home.data
    home_text = home.get_data(as_text=True)
    assert 'href="/scan"' in home_text and "報工掃描" in home_text
    assert "未完成" in home_text
    assert "已完成" in home_text
    incomplete = client.get("/reports?status_group=incomplete")
    assert incomplete.status_code == 200
    assert "E17-01" in incomplete.get_data(as_text=True)
    assert "未完成" in incomplete.get_data(as_text=True)

    with app.app_context():
        assert scan(start)["result"] == "success"
    started = client.get("/reports?status_group=incomplete")
    assert "進行中" in started.get_data(as_text=True)


def test_root_is_system_switch(client):
    page = client.get("/")
    assert page.status_code == 200
    assert 'href="/assembly"' in page.get_data(as_text=True)
    assert 'href="/assignment"' in page.get_data(as_text=True)
    assert 'href="/center-height"' in page.get_data(as_text=True)


def test_assembly_flow_selectors_and_model_groups(client, app):
    with app.app_context():
        assert is_tailstock_model("ATTJ-170")
        assert is_tailstock_model("RTH255")
        create_model("HR-255", "HR255")
        create_model("RT-135", "RT135", serial_prefix="W")
        create_model("RTA-170", "RTA170", serial_prefix="J")
        create_model("RTH-255", "RTH255", serial_prefix="K")
        create_model("ATTJ-170", "ATTJ170", serial_prefix="L")
        create_model("HTTJ-170", "HTTJ170", serial_prefix="L")
        create_model("TTJ-170", "TTJ170", serial_prefix="L")
    home = client.get("/assembly").get_data(as_text=True)
    assert 'href="/jobs/type"' in home
    assert "報工掃描" in home and "報表匯出" in home
    assert "生產管理" not in home and 'href="/production-management"' not in home
    assert "資料安全" in home
    first = client.get("/jobs/type").get_data(as_text=True)
    assert 'href="/jobs/new?flow=standard"' in first
    assert 'href="/jobs/tailstock"' in first
    tailstock = client.get("/jobs/tailstock").get_data(as_text=True)
    assert 'href="/jobs/new?flow=r"' in tailstock
    assert 'href="/jobs/new?flow=ttj"' in tailstock
    standard = client.get("/jobs/new?flow=standard").get_data(as_text=True)
    r_form = client.get("/jobs/new?flow=r").get_data(as_text=True)
    ttj_form = client.get("/jobs/new?flow=ttj").get_data(as_text=True)
    assert "HR-255" in standard and "TTJ-170" not in standard and "RT-135" not in standard
    assert all(name in r_form for name in ("RT-135", "RTA-170", "RTH-255"))
    assert "ATTJ-170" not in r_form
    assert all(name in ttj_form for name in ("ATTJ-170", "HTTJ-170", "TTJ-170"))
    assert "RT-135" not in ttj_form and ttj_form.count('<input name="serial_suffixes"') == 30


def test_ttj_nonconsecutive_serial_batch_scans_as_one_batch(client, app):
    with app.app_context():
        model_id = create_model("ATTJ-170", "ATTJ170", serial_prefix="L")
        create_assembly_worker("王小明")
    response = client.post("/jobs", data={"flow": "ttj", "model_id": model_id, "serial_numbers": ["L17-01", "", "L17-04", "L17-07"], "operator_name": "王小明"})
    assert response.status_code == 302 and "/batches/" in response.location
    with app.app_context():
        db = get_db()
        jobs = db.execute("SELECT product_serial FROM job_run ORDER BY id").fetchall()
        assert [job["product_serial"] for job in jobs] == ["L17-01", "L17-04", "L17-07"]
        batch = db.execute("SELECT batch_id,selection_mode FROM production_batch").fetchone()
        assert batch["selection_mode"] == "serial_list"
        records = db.execute("SELECT barcode_type,payload FROM barcode_record WHERE batch_id=? ORDER BY barcode_type DESC", (batch["batch_id"],)).fetchall()
        assert len(records) == 2
        assert scan(next(row["payload"] for row in records if row["barcode_type"] == "START"))["result"] == "success"
        assert scan(next(row["payload"] for row in records if row["barcode_type"] == "FINISH"))["result"] == "success"
        machines = db.execute("SELECT product_serial,painted_at FROM production_machine ORDER BY product_serial").fetchall()
        assert [machine["product_serial"] for machine in machines] == ["L17-01", "L17-04", "L17-07"]
        assert all(machine["painted_at"] for machine in machines)
        assert len(db.execute("SELECT id FROM production_machine WHERE painted_at IS NOT NULL").fetchall()) == 3
    preview = client.get(response.location).get_data(as_text=True)
    assert "L17-01、L17-04、L17-07" in preview
    recent = client.get("/batches/recent").get_data(as_text=True)
    assert "L17-01、L17-04、L17-07" in recent


def test_ttj_serial_list_rejects_duplicate_and_existing_serials(app):
    with app.app_context():
        attj = create_model("ATTJ-170", "ATTJ170", serial_prefix="L")
        httj = create_model("HTTJ-170", "HTTJ170", serial_prefix="L")
        with pytest.raises(ValueError, match="第 2 格製號重複"):
            create_serial_list_batch(attj, "L17-01\nl17-01", "operator")
        create_serial_list_batch(attj, "L17-01\nL17-04", "operator")
        with pytest.raises(ValueError, match="L17-04"):
            create_serial_list_batch(httj, "L17-04", "operator")
        assert get_db().execute("SELECT COUNT(*) FROM production_batch").fetchone()[0] == 1


def test_ttj_form_keeps_serials_on_validation_error(client, app):
    with app.app_context():
        model_id = create_model("TTJ-170", "TTJ170", serial_prefix="L")
        create_assembly_worker("王小明")
    response = client.post("/jobs", data={"flow": "ttj", "model_id": model_id, "serial_numbers": ["L17-03", "L17-03"], "operator_name": "王小明"})
    assert response.status_code == 400
    page = response.get_data(as_text=True)
    assert "第 2 格製號重複" in page
    assert page.count('name="serial_suffixes" value="03"') == 2
    assert 'name="serial_year" value="17"' in page
    with app.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM production_batch").fetchone()[0] == 0


def test_ttj_thirty_slot_limit_and_label_summary(client, app):
    with app.app_context():
        model_id = create_model("TTJ-170", "TTJ170", serial_prefix="L")
        serials = [f"L17-{number:02d}" for number in range(1, 31)]
        batch_id, _ = create_serial_list_batch(model_id, "\n".join(serials), "operator")
        ensure_barcodes(batch_id)
        with pytest.raises(ValueError, match="最多輸入 30 台"):
            create_serial_list_batch(model_id, "\n".join(f"L18-{number:02d}" for number in range(1, 32)), "operator")
    preview = client.get(f"/batches/{batch_id}/print").get_data(as_text=True)
    assert "L17-01、L17-02、L17-03 等 30 台" in preview
    assert "L17-30" in preview


def test_brand_returns_to_the_current_system_home(client):
    assignment_page = client.get("/orders").get_data(as_text=True)
    assert 'class="brand" href="/assignment"' in assignment_page
    assembly_page = client.get("/assembly").get_data(as_text=True)
    assert 'class="brand" href="/assembly"' in assembly_page
    assert '<body class="assembly-theme assembly-home">' in assembly_page
    assert 'class="assembly-version"' in assembly_page
    assert 'Update9-CompactPages-1224' in assembly_page
    assert '<body class="assembly-theme">' not in assignment_page
    assert 'Update6-TotalHours-1224' not in assignment_page
    assert 'href="/">回到首頁</a>' in assembly_page


def test_assignment_home_has_work_entries(client):
    page = client.get("/assignment")
    assert page.status_code == 200
    body = page.get_data(as_text=True)
    assert 'href="/orders/new"' in body
    assert 'href="/orders"' in body
    assert 'href="/production-management"' in body
    assert 'href="/tailstock-pairing"' not in body
    assert 'href="/completed-assignments"' not in body

def test_report_status_group_filters_created_and_finished(client, app):
    model_id, _ = setup_data(app)
    with app.app_context():
        batch_id, _ = create_batch(model_id, 2026, 1, 1, "operator")
        ensure_barcodes(batch_id)
        records = get_db().execute("SELECT barcode_type,payload FROM barcode_record WHERE batch_id=?", (batch_id,)).fetchall()
        payloads = {row["barcode_type"]: row["payload"] for row in records}
        assert scan(payloads["START"])["result"] == "success"
        assert scan(payloads["FINISH"])["result"] == "success"

    assert "無資料" in client.get("/reports?status_group=incomplete").get_data(as_text=True)
    finished = client.get("/reports?status_group=finished")
    assert "已完成" in finished.get_data(as_text=True)
    assert "E17-01" in finished.get_data(as_text=True)


def test_report_operator_dropdown_includes_inactive_and_historical_names(client, app):
    with app.app_context():
        model_id = create_model("HR-255", "HR255")
        create_assembly_worker("王小明")
        create_assembly_worker("王小明二")
        inactive_id = create_assembly_worker("李小華")
        for number, name in enumerate(("王小明", "王小明二", "李小華", "歷史員"), start=1):
            create_batch(model_id, 2026, number, 1, name)
        set_assembly_worker_active(inactive_id, False)

    page = client.get("/reports").get_data(as_text=True)
    assert '<select name="operator_name">' in page
    assert '<option value="">全部</option>' in page
    for name in ("王小明", "王小明二", "李小華", "歷史員"):
        assert f'<option value="{name}"' in page

    filtered = client.get("/reports", query_string={"operator_name": "王小明"}).get_data(as_text=True)
    assert '<option value="王小明" selected>王小明</option>' in filtered
    assert "E17-01" in filtered
    assert "E17-02" not in filtered
    assert "共 1 筆產品" in filtered


def test_report_summarizes_quantities_by_operator_and_respects_filters(client, app):
    with app.app_context():
        model_id = create_model("HR-255", "HR255")
        create_batch(model_id, 2026, 1, 3, "王小明")
        create_batch(model_id, 2026, 4, 2, "李小華")
        jobs = get_db().execute("SELECT product_serial FROM job_run ORDER BY product_serial").fetchall()
        get_db().execute("UPDATE job_run SET status='finished' WHERE product_serial IN (?, ?)", (jobs[0]["product_serial"], jobs[1]["product_serial"]))
        get_db().execute("UPDATE job_run SET status='started' WHERE product_serial=?", (jobs[2]["product_serial"],))
        get_db().execute("UPDATE job_run SET status='cancelled' WHERE product_serial=?", (jobs[4]["product_serial"],))
        get_db().commit()

        summaries = summarize_report_by_operator(query_report({}))
        assert summaries == [
            {"operator_name": "王小明", "assembly_quantity": 3, "finished": 2, "started": 1, "paused": 0, "created": 0, "cancelled": 0, "completion_rate": 66.7},
            {"operator_name": "李小華", "assembly_quantity": 1, "finished": 0, "started": 0, "paused": 0, "created": 1, "cancelled": 1, "completion_rate": 0.0},
        ]

    page = client.get("/reports").get_data(as_text=True)
    assert "組裝人員統計" in page
    assert "完成率" in page
    assert "66.7%" in page

    filtered = client.get("/reports", query_string={"operator_name": "李小華"}).get_data(as_text=True)
    summary_section = filtered.split("<h2>組裝人員統計</h2>", 1)[1].split("<h2>產品明細</h2>", 1)[0]
    assert "王小明" not in summary_section
    assert "李小華" in summary_section


def test_backup_and_restore_are_verified(app, tmp_path):
    model_id, machine_ids = setup_data(app)
    with app.app_context():
        backup = backup_database(str(tmp_path / "backups"))
        assert verify_sqlite_backup(backup) == backup
        safety = restore_database(backup, app.config["DATABASE"], app.config["BACKUP_DIRECTORY"], "admin")
        assert safety.is_file()


def test_debug_clear_rejects_missing_confirmation_and_master_dependencies(client, app):
    with app.app_context():
        model_id = create_model("HR-255", "HR255")
        create_assembly_worker("王小明")
        create_batch(model_id, 2026, 1, 1, "王小明")

    page = client.get("/debug/clear")
    assert page.status_code == 200
    assert "1 批" in page.get_data(as_text=True)
    with client.session_transaction() as session:
        token = session["debug_clear_token"]

    for data in (
        {"items": "production", "confirmation": "清除"},
        {"items": "production", "confirmation": "wrong", "csrf_token": token},
        {"items": "models", "confirmation": "清除", "csrf_token": token},
    ):
        assert client.post("/debug/clear", data=data).status_code == 302
    with app.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM job_run").fetchone()[0] == 1
        assert get_db().execute("SELECT COUNT(*) FROM model_master").fetchone()[0] == 1
        assert get_db().execute("SELECT COUNT(*) FROM audit_log WHERE action='debug_clear'").fetchone()[0] == 0

    with app.app_context():
        scan("invalid")
    assert client.post("/debug/clear", data={"items": "scans", "confirmation": "清除", "csrf_token": token}).status_code == 302
    with app.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM scan_event").fetchone()[0] == 0
        assert get_db().execute("SELECT COUNT(*) FROM job_run").fetchone()[0] == 1


def test_debug_clear_selected_data_has_recoverable_backup(client, app):
    with app.app_context():
        model_id = create_model("HR-255", "HR255")
        create_machine_range(model_id, "E", 1, 1, 2)
        create_assembly_worker("王小明")
        batch_id, _ = create_batch(model_id, 2026, 1, 2, "王小明")
        ensure_barcodes(batch_id)
        scan("invalid")

    client.get("/debug/clear")
    with client.session_transaction() as session:
        token = session["debug_clear_token"]
    response = client.post("/debug/clear", data={
        "items": ["production", "workers", "models"],
        "confirmation": "清除",
        "csrf_token": token,
    })
    assert response.status_code == 302
    with app.app_context():
        db = get_db()
        for table in ("production_batch", "job_run", "barcode_record", "scan_event", "assembly_worker", "model_master", "machine_master"):
            assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM app_settings").fetchone()[0] == 2
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        log = db.execute("SELECT details FROM audit_log WHERE action='debug_clear'").fetchone()
        assert log is not None

    backups = list(Path(app.config["BACKUP_DIRECTORY"]).glob("intjr_backup_*.db"))
    assert len(backups) == 1
    assert verify_sqlite_backup(backups[0]) == backups[0]
    with sqlite3.connect(backups[0]) as original:
        assert original.execute("SELECT COUNT(*) FROM job_run").fetchone()[0] == 2
        assert original.execute("SELECT COUNT(*) FROM model_master").fetchone()[0] == 1



def test_inspection_table_accepts_unpainted_completed_machine_and_preserves_pairing_height(client, app):
    with app.app_context():
        model_id = create_model("HR-255", "HR255", serial_prefix="E")
        batch_id, _ = create_batch(model_id, 2026, 1, 2, "operator")
        complete_batch_for_test(batch_id)
        machine = get_db().execute("SELECT * FROM production_machine ORDER BY id").fetchone()
        assert machine["painted_at"] is None
        serial = machine["product_serial"]
        machine_id = machine["id"]

    page = client.get("/center-height?profile=standard").get_data(as_text=True)
    assert serial in page
    assert "真直度" not in page and "分割精度" not in page
    assert 'name="center_height"' not in page
    assert f"/center-height/sheet/{machine_id}" in page
    detail = client.get(f"/center-height/machines/{machine_id}").get_data(as_text=True)
    assert "真直度" in detail and "分割精度" in detail
    assert 'name="center_height"' in detail

    response = client.post(f"/center-height/machines/{machine_id}", data={
        "center_height": "190.002",
        "straightness": "0.006",
        "indexing_accuracy": '12"13"(5"6")',
        "operator_name": "檢測員",
    }, follow_redirects=True)
    assert response.status_code == 200
    assert "三次元量測值已儲存" in response.get_data(as_text=True)
    with app.app_context():
        row = get_db().execute("SELECT center_height_microns,painted_at FROM production_machine WHERE product_serial=?", (serial,)).fetchone()
        assert row["center_height_microns"] == 190002 and row["painted_at"] is None
        assert get_db().execute("SELECT COUNT(*) FROM production_machine WHERE center_height_microns IS NULL").fetchone()[0] == 1
        metrics = dict(get_db().execute("SELECT metric_key,value_text FROM machine_inspection_metric"))
        assert metrics["straightness"] == "0.006"
        assert metrics["indexing_accuracy"] == '12"13"(5"6")'
        machines, profile, _ = list_inspection_machines(serial, "standard")
        assert profile == "standard"
        assert machines[0]["measurements"]["center_height"] == "190.002"
        with pytest.raises(ValueError, match="真直度"):
            record_inspection_by_serial(serial, {"center_height": "200.000", "straightness": "invalid"}, "檢測員")
        assert get_db().execute("SELECT center_height_microns FROM production_machine WHERE product_serial=?", (serial,)).fetchone()[0] == 190002


def test_five_axis_inspection_has_no_center_height_field(client, app):
    with app.app_context():
        model_id = create_model("FHR-255", "FHR255", serial_prefix="Z")
        batch_id, _ = create_batch(model_id, 2026, 1, 1, "operator", assembly_stage="組")
        assert production_inventory()[1] == []
        complete_batch_for_test(batch_id)
        machine = get_db().execute("SELECT id,product_serial FROM production_machine").fetchone()
        assert machine is not None
        assert get_db().execute(
            "SELECT COUNT(*) FROM job_run WHERE product_serial=? AND assembly_stage IN ('旋','傾','尾')",
            (machine["product_serial"],),
        ).fetchone()[0] == 0
        serial = machine["product_serial"]
        machine_id = machine["id"]
    page = client.get("/center-height?profile=fhr").get_data(as_text=True)
    assert "傾斜中心線與底部平行度" not in page
    assert 'name="center_height"' not in page
    detail = client.get(f"/center-height/machines/{machine_id}").get_data(as_text=True)
    assert "傾斜中心線與底部平行度" in detail
    assert 'name="center_height"' not in detail
    client.post(f"/center-height/machines/{machine_id}", data={"runout": "0.004", "operator_name": "檢測員"})
    with app.app_context():
        assert get_db().execute("SELECT center_height_microns FROM production_machine WHERE product_serial=?", (serial,)).fetchone()[0] is None
        assert get_db().execute("SELECT value_text FROM machine_inspection_metric WHERE metric_key='runout'").fetchone()[0] == "0.004"


def test_inspection_detail_requires_workflow_password(app):
    locked = app.test_client()
    assert locked.get("/center-height/machines/1").status_code == 302
    assert locked.post("/center-height/machines/1", data={"center_height": "190.000"}).status_code == 302


def test_calibration_values_can_be_entered_manually(client, app):
    with app.app_context():
        model_id = create_model("HR-255", "HR255", serial_prefix="E")
        batch_id, _ = create_batch(model_id, 2026, 1, 1, "operator")
        complete_batch_for_test(batch_id)
        machine = get_db().execute("SELECT id,product_serial FROM production_machine").fetchone()
        for key, value in (("back_parallelism", "0.004"), ("center_hole_runout", "0.006")):
            get_db().execute(
                "INSERT INTO machine_inspection_metric(machine_id,metric_key,value_text,updated_at,updated_by) VALUES(?,?,?,?,?)",
                (machine["id"], key, value, "2026-12-21T00:00:00", "校機"),
            )
        get_db().commit()

    list_page = client.get("/center-height?profile=standard").get_data(as_text=True)
    assert "0.004" not in list_page and "0.006" not in list_page
    detail_url = f'/center-height/machines/{machine["id"]}'
    detail = client.get(detail_url).get_data(as_text=True)
    assert 'name="back_parallelism"' in detail
    assert 'name="center_hole_runout"' in detail
    assert "0.004" in detail and "0.006" in detail

    client.post(detail_url, data={
        "center_height": "190.002",
        "back_parallelism": "0.999",
        "center_hole_runout": "0.999",
        "operator_name": "三次元",
    })
    with app.app_context():
        saved = dict(get_db().execute(
            "SELECT metric_key,value_text FROM machine_inspection_metric WHERE machine_id=?",
            (machine["id"],),
        ))
        assert saved["back_parallelism"] == "0.999"
        assert saved["center_hole_runout"] == "0.999"
        assert get_db().execute(
            "SELECT center_height_microns FROM production_machine WHERE id=?", (machine["id"],)
        ).fetchone()[0] == 190002


def test_inspection_categories_separate_four_five_and_tailstock(client, app):
    from app.inspection import category_for_model, profile_for_model, series_for_model

    assert (category_for_model("CHI-500x630+CTH-500"), series_for_model("CHI-500x630+CTH-500"), profile_for_model("CHI-500x630+CTH-500")) == ("four", "cxx", "cxx")
    assert (category_for_model("MTHR-255"), series_for_model("MTHR-255")) == ("five", "mthr")
    assert (category_for_model("RTA-170"), series_for_model("RTA-170")) == ("tailstock", "rta")

    with app.app_context():
        mthr = create_model("MTHR-255", "MTHR255", serial_prefix="M")
        fhr = create_model("FHR-255", "FHR255", serial_prefix="F")
        rta = create_model("RTA-170", "RTA170", serial_prefix="T")
        for model_id, stage in ((mthr, None), (fhr, "組"), (rta, None)):
            batch_id, _ = create_batch(model_id, 2026, 1, 1, "operator", assembly_stage=stage)
            complete_batch_for_test(batch_id)

    mthr_job = client.get(f"/jobs/new?model_id={mthr}").get_data(as_text=True)
    assert '<select name="assembly_stage" disabled>' in mthr_job
    mthr_page = client.get("/center-height?category=five&series=mthr").get_data(as_text=True)
    assert '<option value="five" selected>五軸</option>' in mthr_page
    assert '<option value="mthr" selected>MTHR（四軸半）</option>' in mthr_page
    assert "M17-01" in mthr_page and "F17-01" not in mthr_page and "T17-01" not in mthr_page
    assert "F17-01" in client.get("/center-height?category=five&series=fhr").get_data(as_text=True)
    assert "T17-01" in client.get("/center-height?category=tailstock&series=rta").get_data(as_text=True)
    scanned = client.get("/center-height?category=four&series=ar&q=M17-01").get_data(as_text=True)
    assert '<option value="five" selected>五軸</option>' in scanned
    assert "M17-01" in scanned
    all_page = client.get("/center-height?category=all&series=all").get_data(as_text=True)
    assert '<option value="all" selected>全部</option>' in all_page
    assert all(serial in all_page for serial in ("M17-01", "F17-01", "T17-01"))
    five_page = client.get("/center-height?category=five&series=all").get_data(as_text=True)
    assert "M17-01" in five_page and "F17-01" in five_page and "T17-01" not in five_page


def test_excel_history_import_is_reversible_archive_and_replaces_measurements(client, app, monkeypatch):
    from app import import_excel_history as importer
    from app.inspection_export_layout import SOURCE_LAYOUTS

    with app.app_context():
        model_id = create_model("AR-170", "AR170", serial_prefix="P")
        batch_id, _ = create_batch(model_id, 2026, 1, 1, "operator")
        complete_batch_for_test(batch_id)
        db = get_db()
        machine = db.execute("SELECT id,product_serial FROM production_machine").fetchone()
        layout = SOURCE_LAYOUTS[0]
        values = [machine["product_serial"], None, "AR-170", None, None, 190.002]
        monkeypatch.setattr(importer, "read_rows", lambda path: iter([(layout, 5, values)]))
        stats = importer.import_workbook(db, "unused", apply=True)
        assert stats["measurement_cells"] == 1
        assert db.execute("SELECT center_height_microns FROM production_machine").fetchone()[0] == 190002
        assert db.execute("SELECT COUNT(*) FROM excel_history_row").fetchone()[0] == 1
    page = client.get("/center-height/history").get_data(as_text=True)
    assert machine["product_serial"] in page


def test_inspection_sheet_edits_only_selected_row(client, app):
    with app.app_context():
        model_id = create_model("AR-170", "AR170", serial_prefix="P")
        batch_id, _ = create_batch(model_id, 2026, 1, 26, "operator")
        complete_batch_for_test(batch_id)
        machines = get_db().execute("SELECT id,product_serial FROM production_machine ORDER BY product_serial").fetchall()
    last = machines[-1]["id"]
    sheet = client.get(f"/center-height/sheet/{last}").get_data(as_text=True)
    assert "第 2 / 2 頁" in sheet
    assert 'name="center_height"' in sheet
    response = client.post(f"/center-height/sheet/{last}/save", data={"center_height": "190.002", "operator_name": "檢測員"}, headers={"Accept": "application/json"})
    assert response.status_code == 200 and response.json["ok"]
    bad = client.post(f"/center-height/sheet/{last}/save", data={"center_height": "invalid"}, headers={"Accept": "application/json"})
    assert bad.status_code == 400
    with app.app_context():
        assert get_db().execute("SELECT center_height_microns FROM production_machine WHERE id=?", (last,)).fetchone()[0] == 190002
        assert get_db().execute("SELECT COUNT(*) FROM production_machine WHERE center_height_microns IS NOT NULL").fetchone()[0] == 1


def test_inspection_pagination_keeps_filters(client, app):
    with app.app_context():
        model_id = create_model("AR-170", "AR170", serial_prefix="P")
        batch_id, _ = create_batch(model_id, 2026, 1, 26, "operator")
        complete_batch_for_test(batch_id)
    first = client.get("/center-height?category=all&series=all").get_data(as_text=True)
    second = client.get("/center-height?category=all&series=all&page=2").get_data(as_text=True)
    assert first.count('class="inspection-model-link"') == 25
    assert second.count('class="inspection-model-link"') == 1
    assert "下一頁" in first and "上一頁" in second
    assert "第 2 / 2 頁" in second


def test_inspection_series_menu_sorts_english_names_and_keeps_other_last(client):
    import json
    import re

    page = client.get("/center-height?category=four").get_data(as_text=True)
    serialized = re.search(r"const inspectionSeries = (.*?);", page)
    assert serialized is not None
    browser_options = json.loads(serialized.group(1))
    for options in browser_options.values():
        assert options[-1][0].endswith("_other")
        labels = [label for _, label in options[:-1]]
        assert labels == sorted(labels, key=str.casefold)

    rendered = page.split('id="inspection-series">', 1)[1].split("</select>", 1)[0]
    rendered_keys = re.findall(r'<option value="([^"]+)"', rendered)
    assert rendered_keys == ["all", *[key for key, _ in browser_options["four"]]]


def test_inspection_export_matches_manufacturing_sheets_and_includes_unmeasured_serials(client, app):
    from io import BytesIO
    from openpyxl import load_workbook
    from app.inspection_export_layout import SOURCE_LAYOUTS

    with app.app_context():
        hr = create_model("HR-255", "HR255", serial_prefix="E")
        fhr = create_model("FHR-255CL", "FHR255CL", serial_prefix="S")
        hr_batch, _ = create_batch(hr, 2026, 1, 2, "operator")
        complete_batch_for_test(hr_batch)
        unmeasured_batch, _ = create_batch(hr, 2026, 3, 1, "operator")
        get_db().execute(
            "UPDATE job_run SET manufacturing_year=NULL,created_at='2026-12-01T00:00:00+00:00' WHERE product_serial='E17-03'"
        )
        get_db().commit()
        for stage in ("旋", "傾", "尾", "組"):
            batch_id, _ = create_batch(fhr, 2026, 1, 1, "operator", assembly_stage=stage)
            complete_batch_for_test(batch_id)
        record_inspection_by_serial("E17-01", {"center_height": "190.002", "straightness": "0.006"}, "三次元")
        hr_machine_id = get_db().execute(
            "SELECT id FROM production_machine WHERE product_serial='E17-01'"
        ).fetchone()[0]
        mark_machine_painted(hr_machine_id, "2026-12-01", "admin")
        order_id = create_sales_order("A-TEST", "", "admin", [(hr, 1)], customer_name="測試客戶")
        order_line_id = get_db().execute(
            "SELECT id FROM sales_order_line WHERE order_id=?", (order_id,)
        ).fetchone()[0]
        assign_machine(hr_machine_id, order_line_id, "admin")

    page = client.get("/center-height?category=four&series=ar").get_data(as_text=True)
    export_form = page.split('action="/center-height/export"', 1)[1].split("</form>", 1)[0]
    assert '<option value="">全部系列</option>' in export_form
    assert '<option value="hr">HR</option>' in export_form
    assert '<optgroup label="四軸">' in export_form
    assert '<optgroup label="五軸">' in export_form
    assert '<optgroup label="尾座">' in export_form
    assert 'type="hidden" name="series"' not in export_form
    assert '<option value="2026">2026</option>' in page

    full_response = client.get("/center-height/export?year=2026&scope=all")
    assert full_response.status_code == 200
    full = load_workbook(BytesIO(full_response.data), read_only=True, data_only=False)
    assert full.sheetnames == [layout["name"] for layout in SOURCE_LAYOUTS]
    hr_sheet = full["HR-255"]
    assert [hr_sheet.cell(4, col).value for col in range(1, 19)] == [
        header.replace("分度精度", "分割精度")
        for header in next(layout["headers"] for layout in SOURCE_LAYOUTS if layout["name"] == "HR-255")
    ]
    assert [hr_sheet.cell(row, 1).value for row in (5, 6, 7)] == ["E17-01", "E17-02", "E17-03"]
    assert hr_sheet["F5"].value == 190.002 and hr_sheet["G5"].value == 0.006
    assert hr_sheet["B5"].value == "測試客戶" and hr_sheet["E5"].value == "A-TEST"
    assert hr_sheet["F6"].value is None and hr_sheet["F7"].value is None
    assert hr_sheet["D5"].value is None  # Warranty-card number is not held by this system.
    assert full["FHR-五軸系列"].max_row == 3  # Four assembly stages make one serial row.
    assert full["FHR-五軸系列"]["A3"].value == "S17-01"

    single_response = client.get("/center-height/export?year=2026&series=hr")
    single = load_workbook(BytesIO(single_response.data), read_only=True)
    assert single.sheetnames == ["HR-255"]
    assert single["HR-255"].max_row == 7


def test_inspection_export_requires_workflow_password(app):
    locked = app.test_client()
    assert locked.get("/center-height/export?year=2026&scope=all").status_code == 302

