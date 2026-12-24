from datetime import datetime, timedelta, timezone

import pytest

from app.db import get_db
from app.services import (
    PAUSE_BARCODE, create_batch, create_model, ensure_barcodes, job_duration,
    query_report, report_status, scan,
)


@pytest.mark.parametrize("mode", ["batch", "job_run"])
def test_pause_resume_finish(app, monkeypatch, mode):
    import app.services as services

    clock = [datetime(2027, 1, 4, 0, 0, tzinfo=timezone.utc)]
    monkeypatch.setattr(services, "utc_now", lambda: clock[0].isoformat(timespec="seconds"))
    with app.app_context():
        services.set_setting("batch_scan_mode", mode, "test")
        model = create_model("HR-255")
        batch, _ = create_batch(model, 2026, 1, 1, "operator")
        ensure_barcodes(batch)
        records = get_db().execute(
            "SELECT barcode_type,payload FROM barcode_record ORDER BY id"
        ).fetchall()
        codes = dict(records)
        assert scan(codes["START"])["result"] == "success"
        clock[0] += timedelta(hours=2)
        assert scan(PAUSE_BARCODE)["result"] == "success"
        assert scan(codes["FINISH"])["message"].startswith("已暫停")
        row = query_report({})[0]
        assert report_status(row) == "已暫停"
        assert row["finished_at"] is None
        clock[0] += timedelta(hours=1, minutes=30)
        assert scan(codes["START"])["message"].startswith("已恢復")
        clock[0] += timedelta(minutes=30)
        assert scan(PAUSE_BARCODE)["result"] == "success"
        assert scan(codes["START"])["result"] == "success"
        clock[0] += timedelta(minutes=15)
        assert scan(codes["FINISH"])["result"] == "invalid"
        assert scan(codes["START"])["result"] == "success"
        assert scan(codes["FINISH"])["result"] == "success"
        row = query_report({})[0]
        assert report_status(row) == "已完成"
        assert job_duration(row) == "02:30:00"
        assert get_db().execute("SELECT COUNT(*) FROM job_pause WHERE resumed_at IS NULL").fetchone()[0] == 0
        assert scan(codes["FINISH"])["result"] == "duplicate"


def test_pause_scanner_isolation_and_timeout(app, client, monkeypatch):
    import app.services as services

    clock = [datetime(2027, 1, 4, 0, 0, tzinfo=timezone.utc)]
    monkeypatch.setattr(services, "utc_now", lambda: clock[0].isoformat(timespec="seconds"))
    with app.app_context():
        model = create_model("HR-255")
        batch, _ = create_batch(model, 2026, 1, 1, "operator")
        ensure_barcodes(batch)
        codes = dict(get_db().execute("SELECT barcode_type,payload FROM barcode_record").fetchall())
        assert scan(codes["START"], scanner_id="A")["result"] == "success"
        assert scan(PAUSE_BARCODE, scanner_id="A")["result"] == "success"
        assert scan(PAUSE_BARCODE, scanner_id="A")["result"] == "duplicate"
        assert scan(codes["START"], scanner_id="B")["result"] == "duplicate"
        clock[0] += timedelta(seconds=31)
        assert scan(codes["FINISH"], scanner_id="A")["result"] == "invalid"
        assert query_report({})[0]["status"] == "started"
        assert scan(PAUSE_BARCODE, scanner_id="A")["result"] == "success"
        assert scan(codes["START"], scanner_id="A")["result"] == "success"
        assert scan(codes["START"], scanner_id="A")["result"] == "success"
        clock[0] += timedelta(minutes=10)
        assert scan(codes["FINISH"], scanner_id="A")["result"] == "success"
        assert job_duration(query_report({})[0]) == "00:10:31"
    assert b"<svg" in client.get("/scan/pause-barcode").data


@pytest.mark.parametrize("mode", ["batch", "job_run"])
def test_finish_while_paused_requires_resume(app, monkeypatch, mode):
    import app.services as services

    clock = [datetime(2027, 1, 4, 2, 0, tzinfo=timezone.utc)]
    monkeypatch.setattr(services, "utc_now", lambda: clock[0].isoformat(timespec="seconds"))
    with app.app_context():
        services.set_setting("batch_scan_mode", mode, "test")
        model = create_model("HR-255")
        batch, _ = create_batch(model, 2026, 1, 1, "operator")
        ensure_barcodes(batch)
        codes = dict(get_db().execute("SELECT barcode_type,payload FROM barcode_record").fetchall())
        assert scan(PAUSE_BARCODE)["result"] == "success"
        assert scan(codes["START"])["result"] == "invalid"
        assert scan(codes["START"])["result"] == "success"
        clock[0] += timedelta(minutes=30)
        scan(PAUSE_BARCODE)
        scan(codes["START"])
        scan(codes["FINISH"])
        clock[0] += timedelta(hours=3)
        result = scan(codes["FINISH"])
        assert result["result"] == "invalid" and "先掃描開始" in result["message"]
        row = query_report({})[0]
        assert report_status(row) == "已暫停" and row["finished_at"] is None
        assert scan(codes["START"])["result"] == "success"
        clock[0] += timedelta(minutes=15)
        assert scan(codes["FINISH"])["result"] == "success"
        assert job_duration(query_report({})[0]) == "00:45:00"


def test_report_separates_paused_and_product_groups(app, client):
    from app.services import summarize_report_by_operator

    with app.app_context():
        model = create_model("HR-255")
        batch, _ = create_batch(model, 2026, 1, 2, "operator")
        ensure_barcodes(batch)
        codes = dict(get_db().execute("SELECT barcode_type,payload FROM barcode_record").fetchall())
        scan(codes["START"])
        scan(PAUSE_BARCODE)
        scan(codes["START"])
        rows = query_report({"status_group": "paused"})
        assert len(rows) == 2
        summary = summarize_report_by_operator(rows)[0]
        assert summary["paused"] == 2 and summary["started"] == 0
        scan(codes["START"])
        scan(codes["FINISH"])
        create_batch(model, 2026, 3, 1, "operator")
        assert not query_report({"status_group": "paused"})
    page = client.get("/reports").get_data(as_text=True)
    assert "共 3 筆產品" in page
    assert "產品明細分類" not in page
    assert "共 2 筆產品" in client.get("/reports?status_group=finished").get_data(as_text=True)
    assert 'value="paused"' in page


def test_report_mixed_statuses_paginate_25_and_preserve_filters(app, client):
    from html import unescape

    with app.app_context():
        model = create_model("HR-255")
        create_batch(model, 2026, 1, 30, "operator")
        batch, _ = create_batch(model, 2026, 31, 28, "operator")
        get_db().execute("UPDATE job_run SET status='finished' WHERE batch_id=?", (batch,))
        get_db().commit()

    first = client.get("/reports?model_name=HR-255").get_data(as_text=True)
    assert "共 58 筆產品" in first
    assert first.count("<td>HR-255</td>") == 25
    assert "第 1 / 3 頁" in first
    assert 'class="report-pagination"' in first
    assert 'aria-current="page">1</a>' in first
    assert "model_name=HR-255&page=2" in unescape(first)
    second = client.get("/reports?model_name=HR-255&page=2").get_data(as_text=True)
    assert second.count("<td>HR-255</td>") == 25
    assert 'aria-current="page">2</a>' in second
    last = client.get("/reports?model_name=HR-255&page=3").get_data(as_text=True)
    assert last.count("<td>HR-255</td>") == 8
    assert "第 3 / 3 頁" in last
    finished = client.get("/reports?status_group=finished&page=2").get_data(as_text=True)
    assert finished.count("<td>HR-255</td>") == 3
    assert "status_group=finished&page=2" in unescape(finished)
