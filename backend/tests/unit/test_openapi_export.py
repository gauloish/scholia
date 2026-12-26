import json
from pathlib import Path

from scripts.export_openapi import export_openapi


def test_openapi_export_writes_deterministic_schema(tmp_path: Path) -> None:
    out_file = tmp_path / "openapi.json"
    written = export_openapi(out_file)
    assert written == out_file

    schema = json.loads(out_file.read_text(encoding="utf-8"))
    assert schema["info"]["title"] == "Scholia API"
    assert "/api/v1/health" in schema["paths"]
    assert schema["paths"]["/api/v1/health"]["get"]["operationId"] == "getHealth"
