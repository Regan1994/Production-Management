from app.db import get_db
from app.services import create_model, create_assembly_worker, create_sales_order, compatible_model_ids, list_selectable_models, list_order_lines
from app.services import update_model
import pytest


def test_combined_models_and_shared_serial_year(client, app):
    with app.app_context():
        basic = create_model("TTJ-210")
        other = create_model("TTJ-255")
        variant = create_model("TTJ-255(TRYT)")
        create_assembly_worker("operator")
        models = {row["model_name"]: row["id"] for row in list_selectable_models()}
        combined = models["TTJ-210/250/255"]
        assert "TTJ-210" not in models and "TTJ-255" not in models
        assert "TTJ-255(TRYT)" in models
        assert set(compatible_model_ids(combined)) == {basic, other, combined}
        assert compatible_model_ids(variant) == [variant]
        create_sales_order("ORDER-1", "", "operator", [(basic, 2)])
        assert list_order_lines()[0]["model_id"] == combined
    response = client.post("/jobs", data={"flow": "ttj", "model_id": combined, "serial_year": "17", "serial_suffixes": ["03", "", "08"], "operator_name": "operator"})
    assert response.status_code == 302 and "/batches/" in response.location
    with app.app_context():
        jobs = get_db().execute("SELECT product_serial,model_name_snapshot FROM job_run ORDER BY id").fetchall()
        assert [(row[0], row[1]) for row in jobs] == [("L17-03", "TTJ-210/250/255"), ("L17-08", "TTJ-210/250/255")]


def test_create_name_after_legacy_rename_keeps_original_code(app):
    with app.app_context():
        old_id = create_model("HR-255")
        update_model(old_id, "HR-255A")
        new_id = create_model("HR-255")
        rows = get_db().execute("SELECT id,model_name,model_code FROM model_master ORDER BY id").fetchall()
        assert [tuple(row) for row in rows] == [(old_id, "HR-255A", "HR-255"), (new_id, "HR-255", "HR-255~2")]
        with pytest.raises(ValueError, match="HR-255（啟用）"):
            create_model("hr-255")
        update_model(new_id, "HR-255", is_active=False)
        with pytest.raises(ValueError, match="HR-255（停用）"):
            create_model("HR-255")


def test_combined_model_code_collision_does_not_block_creation(app):
    with app.app_context():
        create_model("Legacy", "GROUP-TTJ-210/250/255")
        create_model("TTJ-210")
        combined = get_db().execute("SELECT model_code FROM model_master WHERE model_name='TTJ-210/250/255'").fetchone()
        assert combined[0] == "GROUP-TTJ-210/250/255~2"
