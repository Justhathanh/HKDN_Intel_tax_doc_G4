import math

# Only add keys here after explicit PO approval.
APPROVED_SETTINGS = frozenset()

SETTING_SPECS = {
    "max_attempts": {
        "default": 3,
        "type": "integer",
        "min": 1,
        "max": 10,
    },
    "ocr_timeout_seconds": {
        "default": 30,
        "type": "integer",
        "min": 5,
        "max": 120,
    },
    "ocr_max_document_seconds": {
        "default": 480,
        "type": "integer",
        "min": 30,
        "max": 480,
    },
    "ocr_low_confidence_threshold": {
        "default": 0.60,
        "type": "number",
        "min": 0,
        "max": 1,
    },
    "ocr_critical_field_threshold": {
        "default": 0.98,
        "type": "number",
        "min": 0,
        "max": 1,
    },
    "ocr_other_field_threshold": {
        "default": 0.95,
        "type": "number",
        "min": 0,
        "max": 1,
    },
}


def validate_setting(key, value):
    if key not in SETTING_SPECS:
        raise ValueError("Unknown system setting")

    spec = SETTING_SPECS[key]

    if spec["type"] == "integer":
        if type(value) is not int:
            raise ValueError("Expected integer")
    else:
        if type(value) not in (int, float):
            raise ValueError("Expected number")

    if not spec["min"] <= value <= spec["max"]:
        raise ValueError("Value outside allowed range")

    if not math.isfinite(value):
        raise ValueError("Expected finite number")

    return value


def validate_configuration(values):
    for key, value in values.items():
        validate_setting(key, value)

    if values["ocr_timeout_seconds"] > values["ocr_max_document_seconds"]:
        raise ValueError("OCR timeout exceeds document timeout")

    if not (
        values["ocr_low_confidence_threshold"]
        <= values["ocr_other_field_threshold"]
        <= values["ocr_critical_field_threshold"]
    ):
        raise ValueError("Invalid OCR threshold order")

    return values
