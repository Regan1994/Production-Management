from decimal import Decimal, InvalidOperation

# 欄位名稱依 2026 製造表；同名欄位不依 Excel 欄位位置判斷。
FIELDS = {
    "center_height": ("中心高度", "number"),
    "plane_height": ("平面高度", "number"),
    "disc_height": ("盤面高度", "number"),
    "correction": ("補正值", "signed"),
    "straightness": ("真直度", "number"),
    "runout": ("偏擺量", "number"),
    "back_parallelism": ("盤面與轉台背面平行度", "number"),
    "bottom_parallelism": ("盤面與底部平行度", "number"),
    "center_hole_runout": ("中心孔偏擺量", "number"),
    "spindle_hole_runout": ("主軸孔偏擺量", "number"),
    "index_disc_spindle": ("分度盤主軸孔", "number"),
    "perpendicularity": ("垂直度", "number"),
    "block_perpendicularity": ("盤面與定位塊垂直度", "number"),
    "indexing_accuracy": ("分割精度", "text"),
    "tailstock_parallelism": ("與尾座中心線和定位塊平行度", "number"),
    "height_difference": ("轉台與尾座中心高度差", "signed"),
    "tailstock_serial": ("配合尾座製號", "text"),
    "hole_pin_distance": ("中心孔與直銷孔距離", "number"),
    "hole_key_offset": ("中心孔與導鍵偏移量", "signed"),
    "tilt_bottom_parallelism": ("傾斜中心線與底部平行度", "number"),
}

PROFILES = {
    "standard": ("AR／HR／HI／HC／RC", ("center_height", "straightness", "runout", "back_parallelism", "center_hole_runout", "perpendicularity", "block_perpendicularity", "indexing_accuracy", "tailstock_parallelism", "height_difference", "tailstock_serial")),
    "rta": ("RTA／RTH", ("center_height", "straightness", "runout", "center_hole_runout", "perpendicularity", "block_perpendicularity")),
    "rt": ("RT", ("center_height", "straightness", "runout", "spindle_hole_runout", "index_disc_spindle", "perpendicularity", "hole_pin_distance", "block_perpendicularity", "hole_key_offset")),
    "tj": ("TJ", ("center_height",)),
    "fhr": ("FHR 五軸", ("straightness", "runout", "bottom_parallelism", "center_hole_runout", "tilt_bottom_parallelism", "indexing_accuracy", "tailstock_serial")),
    "hhi": ("HHI", ("plane_height", "straightness", "runout", "back_parallelism", "center_hole_runout", "indexing_accuracy")),
    "hhr": ("HHR", ("disc_height", "straightness", "runout", "back_parallelism", "center_hole_runout", "indexing_accuracy")),
    "cxx": ("CXX", ("disc_height", "straightness", "runout", "back_parallelism", "center_hole_runout", "perpendicularity", "block_perpendicularity", "indexing_accuracy")),
    "hhd": ("AD／HHD", ("correction", "center_height", "straightness", "runout", "back_parallelism", "center_hole_runout", "perpendicularity", "block_perpendicularity", "indexing_accuracy", "tailstock_parallelism", "height_difference", "tailstock_serial")),
    "other": ("其他機型", ("center_height", "straightness", "runout")),
}

# The top-level category follows the physical machine type. Measurement
# profiles remain separate because series within a category have different
# fields. MTHR is a five-axis family with the standard single-stage assembly
# workflow (a manually operated half-axis).
CATEGORIES = {"four": "四軸", "five": "五軸", "tailstock": "尾座"}
SERIES_BY_CATEGORY = {
    "four": {
        "ar": "AR／ARs", "hr": "HR", "hi": "HI", "hc": "HC", "rc": "RC",
        "ad_hhd": "AD／HHD", "hhi": "HHI", "hhr": "HHR",
        "cxx": "CHI／CTU／CURC", "four_other": "其他四軸（待確認）",
    },
    "five": {
        "fhr": "FHR", "far": "FAR", "fars": "FARs", "fad": "FAD",
        "fhd": "FHD", "frc": "FRC", "mthr": "MTHR（四軸半）",
        "five_other": "其他五軸（待確認）",
    },
    "tailstock": {
        "rt": "RT", "rta": "RTA", "rth": "RTH", "tj": "ATTJ／HTTJ／TTJ",
        "tailstock_other": "其他尾座（待確認）",
    },
}
# Keep the rendered dropdown and its browser-side category switch in the same
# alphabetical order. JSON objects are sorted by key when Jinja serializes
# them, so the browser receives ordered pairs instead of an object.
SERIES_BY_CATEGORY = {
    category: dict(sorted(options.items(), key=lambda item: (item[0].endswith("_other"), item[1].casefold())))
    for category, options in SERIES_BY_CATEGORY.items()
}
SERIES_OPTIONS_BY_CATEGORY = {
    category: list(options.items()) for category, options in SERIES_BY_CATEGORY.items()
}
SERIES_PROFILE = {
    "ar": "standard", "hr": "standard", "hi": "standard", "hc": "standard", "rc": "standard",
    "ad_hhd": "hhd", "hhi": "hhi", "hhr": "hhr", "cxx": "cxx", "four_other": "other",
    "fhr": "fhr", "far": "standard", "fars": "other", "fad": "other", "fhd": "other",
    "frc": "other", "mthr": "other", "five_other": "other",
    "rt": "rt", "rta": "rta", "rth": "rta", "tj": "tj", "tailstock_other": "other",
}


def category_for_model(model_name):
    name = (model_name or "").strip().upper()
    if name.startswith(("ATTJ-", "HTTJ-", "TTJ-", "TJ-", "RT-", "RTA-", "RTH-", "RTH255")):
        return "tailstock"
    if name.startswith("F") or name.startswith("MTHR-"):
        return "five"
    return "four"


def series_for_model(model_name):
    name = (model_name or "").strip().upper()
    if name.startswith(("ATTJ-", "HTTJ-", "TTJ-", "TJ-")):
        return "tj"
    for prefix, series in (("RTA-", "rta"), ("RTH-", "rth"), ("RTH255", "rth"), ("RT-", "rt")):
        if name.startswith(prefix):
            return series
    for prefix, series in (("FARS-", "fars"), ("FAR-", "far"), ("FHR-", "fhr"),
                           ("FAD-", "fad"), ("FHD-", "fhd"), ("FRC-", "frc"), ("MTHR-", "mthr")):
        if name.startswith(prefix):
            return series
    for prefix, series in (("ARS-", "ar"), ("AR-", "ar"), ("HR-", "hr"),
                           ("HI-", "hi"), ("HC-", "hc"), ("RC-", "rc"),
                           ("AD-", "ad_hhd"), ("HHD", "ad_hhd"),
                           ("HHI", "hhi"), ("HHR", "hhr"),
                           ("CHI-", "cxx"), ("CTU-", "cxx"), ("CURC-", "cxx"), ("CXX", "cxx")):
        if name.startswith(prefix):
            return series
    return {"four": "four_other", "five": "five_other", "tailstock": "tailstock_other"}[category_for_model(name)]

# Calibration values are currently entered manually in the CMM worksheet.
CALIBRATION_FIELDS = frozenset({"back_parallelism", "center_hole_runout"})


def editable_fields(profile):
    return PROFILES[profile][1]


def profile_for_model(model_name):
    name = (model_name or "").upper().replace(" ", "")
    if name.startswith(("ATTJ-", "HTTJ-", "TTJ-", "TJ-")):
        return "tj"
    if name.startswith(("RTA-", "RTH-", "RTH255")):
        return "rta"
    if name.startswith("RT-"):
        return "rt"
    for prefix in ("FHR-", "HHI", "HHR", "CXX", "CHI-", "CTU-", "CURC-", "HHD", "AD-"):
        if name.startswith(prefix):
            if prefix in ("HHD", "AD-"):
                return "hhd"
            if prefix in ("CXX", "CHI-", "CTU-", "CURC-"):
                return "cxx"
            return prefix.rstrip("-").lower()
    if name.startswith(("AR-", "ARS-", "HR-", "HI-", "HC-", "RC-", "FAR-")):
        return "standard"
    return "other"


def clean_measurement(key, value):
    if key not in FIELDS:
        raise ValueError("量測欄位不正確")
    raw = str(value or "").strip()
    if not raw:
        return None
    label, kind = FIELDS[key]
    if kind == "text":
        if len(raw) > 120:
            raise ValueError(f"{label}不可超過 120 字")
        return raw
    try:
        number = Decimal(raw)
    except InvalidOperation as exc:
        raise ValueError(f"{label}必須是數字") from exc
    if not number.is_finite() or number.as_tuple().exponent < -3 or (kind == "number" and number < 0) or (key == "center_height" and number <= 0):
        raise ValueError(f"{label}數值不正確，最多三位小數")
    return f"{number:.3f}"


def profile_for_machine(machine):
    """Use the source worksheet profile when a historical machine has one."""
    stored = machine["inspection_profile"] if "inspection_profile" in machine.keys() else None
    return stored if stored in PROFILES else profile_for_model(machine["model_name_snapshot"])
