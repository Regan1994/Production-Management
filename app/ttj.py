"""The basic TTJ models that share one report and order model."""

TTJ_COMBINED_GROUPS = (
    ("ATTJ-210/255", ("ATTJ-210", "ATTJ-255")),
    ("HTTJ-210/255", ("HTTJ-210", "HTTJ-255")),
    ("TTJ-210/250/255", ("TTJ-210", "TTJ-250", "TTJ-255")),
    ("TTJ-320/320A", ("TTJ-320", "TTJ-320A")),
    ("TTJ-400/400A/500", ("TTJ-400", "TTJ-400A", "TTJ-500")),
)

TTJ_SERIES = ("TTJ", "ATTJ", "HTTJ")

_COMBINED_BY_BASIC_NAME = {
    name: combined
    for combined, basic_names in TTJ_COMBINED_GROUPS
    for name in (combined, *basic_names)
}


def canonical_ttj_model_name(model_name):
    """Keep detailed variants distinct; combine only exact basic names."""
    name = (model_name or "").strip().upper()
    return _COMBINED_BY_BASIC_NAME.get(name, model_name)


def ttj_series(model_name):
    name = (model_name or "").strip().upper()
    return next((series for series in TTJ_SERIES if name.startswith(series + "-")), None)
