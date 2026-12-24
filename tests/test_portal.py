import sqlite3

from app.db import get_db
from app.services import create_model


def seed(app):
    with app.app_context():
        db = get_db()
        model = create_model("AR-125", "AR125")
        for batch, cancelled in [("B1", None), ("B2", "2026-12-23T02:00:00+00:00")]:
            db.execute("""INSERT INTO production_batch
                (batch_id,batch_no,selection_mode,operator_name,created_at,cancelled_at)
                VALUES(?,?,'serial_list','建立人','2026-12-23T01:00:00+00:00',?)""",
                (batch, batch, cancelled))
        for i, batch, serial, qty, status in [
            (1, "B1", "S1", 99, "started"), (2, "B1", "S2", None, "started"),
            (3, "B1", None, 4, "started"), (4, "B1", "S4", None, "finished"),
            (5, "B2", "S5", None, "started"), (6, "B1", "S6", None, "created")
        ]:
            db.execute("""INSERT INTO job_run
                (job_run_id,batch_id,model_id,product_serial,assembly_stage,
                 model_name_snapshot,model_code_snapshot,planned_qty,status,operator_name,
                 started_at,created_at,updated_at)
                VALUES(?,?,?,?, '組','AR-125','AR125',?,?,'組立員',
                       '2026-12-23T09:30:00+08:00','2026-12-23T01:00:00+00:00',
                       '2026-12-23T01:00:00+00:00')""",
                (str(i), batch, model, serial, qty, status))
        db.commit()


def test_portal_auth_and_grouping(app):
    seed(app)
    app.config["PORTAL_SERVICE_KEY"] = "test-secret"
    client = app.test_client()
    path = "/api/portal/v1/active-work"
    for auth in ({}, {"Authorization": "Bearer wrong"}):
        response = client.get(path, headers=auth)
        assert response.status_code == 401
        assert response.headers["Cache-Control"] == "no-store"
    with app.app_context():
        before = list(get_db().iterdump())
    response = client.get(path, headers={"Authorization": "Bearer test-secret"})
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    data = response.get_json()
    assert data["items"] == [{"person": "組立員", "model": "AR-125", "quantity": 6,
                              "stage": "組", "started_at": "2026-12-23T01:30:00+00:00"}]
    assert data["updated_at"].endswith("+00:00")
    with app.app_context():
        assert list(get_db().iterdump()) == before


def test_portal_unconfigured_and_empty(app):
    client = app.test_client()
    path = "/api/portal/v1/active-work"
    app.config["PORTAL_SERVICE_KEY"] = ""
    assert client.get(path, headers={"Authorization": "Bearer "}).status_code == 401
    app.config["PORTAL_SERVICE_KEY"] = "test-secret"
    response = client.get(path, headers={"Authorization": "Bearer test-secret"})
    assert response.status_code == 200
    assert response.get_json()["items"] == []


def test_portal_invalid_data_returns_unavailable(app):
    seed(app)
    with app.app_context():
        get_db().execute("UPDATE job_run SET started_at=NULL WHERE job_run_id='1'")
        get_db().commit()
    app.config["PORTAL_SERVICE_KEY"] = "test-secret"
    response = app.test_client().get("/api/portal/v1/active-work",
                                     headers={"Authorization": "Bearer test-secret"})
    assert response.status_code == 503
    assert response.get_json()["error"] == "service_unavailable"
