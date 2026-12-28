import json
from pathlib import Path

from scripts.export_openapi import export_openapi, normalize_json_numbers


def test_openapi_export_writes_deterministic_schema(tmp_path: Path) -> None:
    out_file = tmp_path / "openapi.json"
    written = export_openapi(out_file)
    assert written == out_file

    schema = json.loads(out_file.read_text(encoding="utf-8"))
    assert schema["info"]["title"] == "Scholia API"
    assert "/api/v1/health" in schema["paths"]
    assert schema["paths"]["/api/v1/health"]["get"]["operationId"] == "getHealth"


def test_normalize_json_numbers_coerces_integral_floats_only() -> None:
    payload = {
        "minimum": 0.0,
        "maximum": 2.0,
        "step": 0.25,
        "enabled": True,
        "disabled": False,
        "nested": [{"default": 1.0, "ratio": 1.5, "label": "0.0"}],
    }

    normalized = normalize_json_numbers(payload)

    assert normalized == {
        "minimum": 0,
        "maximum": 2,
        "step": 0.25,
        "enabled": True,
        "disabled": False,
        "nested": [{"default": 1, "ratio": 1.5, "label": "0.0"}],
    }
    assert type(normalized["minimum"]) is int
    assert type(normalized["maximum"]) is int
    assert type(normalized["step"]) is float
    assert type(normalized["enabled"]) is bool
    assert type(normalized["nested"][0]["default"]) is int
