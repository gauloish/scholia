"""Export the FastAPI OpenAPI 3.1 schema deterministically without starting a live server.

Writes ``backend/openapi.json`` with sorted keys so ``@hey-api/openapi-ts`` and the CI
``openapi-drift`` job operate against a stable single source of truth.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from scholia.core.config import Settings
from scholia.main import create_app

OUTPUT_PATH = Path(__file__).resolve().parent.parent / "openapi.json"


def normalize_json_numbers(value: Any) -> Any:
    """Recursively convert integral floats to ints for Node.js ``JSON.stringify`` parity.

    Python serializes ``0.0`` as ``0.0`` while JavaScript's ``JSON.stringify`` (used by
    ``release-please`` when bumping ``openapi.json``) emits ``0``. Normalizing integral
    floats prevents spurious OpenAPI drift on automated release PRs.

    Args:
        value (Any): Arbitrary JSON-compatible structure (dict, list, or primitive scalar).

    Returns:
        Any: Structurally equivalent value with integral floats coerced to ``int``.
    """
    if isinstance(value, dict):
        return {key: normalize_json_numbers(item) for key, item in value.items()}
    if isinstance(value, list):
        return [normalize_json_numbers(item) for item in value]
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def export_openapi(output_path: Path = OUTPUT_PATH) -> Path:
    """Generate and persist the deterministic OpenAPI JSON document from the FastAPI app.

    Args:
        output_path (Path, optional): Target path for the generated JSON schema.
            Defaults to ``backend/openapi.json``.

    Returns:
        Path: Absolute path of the written OpenAPI schema file.
    """
    app = create_app(Settings(app_env="test"))
    schema = normalize_json_numbers(app.openapi())
    serialized = json.dumps(schema, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    output_path.write_text(serialized, encoding="utf-8")
    return output_path


def main() -> None:
    """CLI entrypoint exporting the OpenAPI schema to disk."""
    written_path = export_openapi()
    print(f"Exported OpenAPI schema to {written_path}")


if __name__ == "__main__":  # pragma: no cover
    main()
