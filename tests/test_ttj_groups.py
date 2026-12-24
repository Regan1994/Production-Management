from app.db import get_db
from app.services import create_model, create_assembly_worker, create_sales_order, compatible_model_ids, list_selectable_models, list_order_lines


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
