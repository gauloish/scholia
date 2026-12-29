"""Deterministic unit tests verifying MVP Docker RAM budget, RNF-06/07, and release readiness."""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

from scholia.core.config import Settings

REPO_ROOT = Path(__file__).resolve().parents[3]


def _parse_mem_limit_mb(raw: str) -> float:
    """Convert Docker Compose ``mem_limit`` shorthand (e.g. ``512m``, ``1g``) to MiB."""
    match = re.fullmatch(r"(\d+(?:\.\d+)?)([kmg])", raw.strip().lower())
    assert match is not None, f"Unsupported mem_limit format: {raw!r}"
    value = float(match.group(1))
    unit = match.group(2)
    if unit == "k":
        return value / 1024.0
    if unit == "m":
        return value
    return value * 1024.0


def test_docker_compose_enforces_ram_budget_localhost_binding_and_no_extra_services() -> None:
    compose_text = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")

    # Extract top-level service blocks cleanly without requiring PyYAML
    services_section = compose_text.split("services:\n", 1)[1].split("\nnetworks:\n", 1)[0]
    service_names = re.findall(r"^  ([a-z0-9_-]+):\s*$", services_section, flags=re.MULTILINE)
    assert set(service_names) == {"postgres", "qdrant", "backend", "worker", "frontend"}

    # RNF-01: Combined mem_limit across all 5 containers must remain <= 3.5 GB (3584 MiB)
    mem_limits = re.findall(r"^\s+mem_limit:\s*(\S+)\s*$", services_section, flags=re.MULTILINE)
    assert len(mem_limits) == 5
    total_mb = sum(_parse_mem_limit_mb(limit) for limit in mem_limits)
    assert total_mb <= 3584.0, f"Combined Docker mem_limit ({total_mb} MiB) exceeds 3.5 GB peak."

    # RNF-07: Every published port must bind strictly to 127.0.0.1
    published_ports = re.findall(r'^\s+-\s+"([^"]+)"\s*$', services_section, flags=re.MULTILINE)
    assert len(published_ports) >= 4
    for mapping in published_ports:
        assert mapping.startswith("127.0.0.1:"), (
            f"Published port {mapping!r} must bind strictly to 127.0.0.1."
        )

    # RNF-06: Backend Dockerfile runs idempotent Alembic migrations automatically on startup
    backend_dockerfile = (REPO_ROOT / "backend" / "Dockerfile").read_text(encoding="utf-8")
    assert "alembic upgrade head" in backend_dockerfile
    assert "exec uvicorn" in backend_dockerfile

    # Worker waits for backend health (ensuring migrations and Qdrant bootstrap finished)
    worker_block = services_section.split("  worker:\n", 1)[1].split("  frontend:\n", 1)[0]
    assert "backend:\n        condition: service_healthy" in worker_block

    # SELinux portability (Fedora/RHEL): host bind mounts carry shared :z relabeling flag
    host_bind_mounts = re.findall(
        r"^\s+-\s+(\./[^\s]+)\s*$",
        services_section,
        flags=re.MULTILINE,
    )
    assert host_bind_mounts, "Expected at least one host bind mount in docker-compose.yml."
    for mount in host_bind_mounts:
        mount_opts = mount.split(":")[2].split(",") if mount.count(":") >= 2 else []
        assert "z" in mount_opts or "Z" in mount_opts, (
            f"Host bind mount {mount!r} must include SELinux relabeling option ('z' or 'Z')."
        )


def test_release_please_manifest_and_extra_files_are_synchronized() -> None:
    config = json.loads((REPO_ROOT / "release-please-config.json").read_text(encoding="utf-8"))
    manifest = json.loads((REPO_ROOT / ".release-please-manifest.json").read_text(encoding="utf-8"))

    manifest_version = manifest["."]
    assert re.fullmatch(r"\d+\.\d+\.\d+", manifest_version)

    pkg_cfg = config["packages"]["."]
    assert pkg_cfg["package-name"] == "scholia"
    assert pkg_cfg["changelog-path"] == "CHANGELOG.md"

    extra_paths = {entry["path"] for entry in pkg_cfg["extra-files"]}
    assert extra_paths == {
        "backend/pyproject.toml",
        "backend/uv.lock",
        "backend/openapi.json",
        "frontend/package.json",
    }

    pyproject = tomllib.loads(
        (REPO_ROOT / "backend" / "pyproject.toml").read_text(encoding="utf-8")
    )
    assert pyproject["project"]["version"] == manifest_version

    openapi = json.loads((REPO_ROOT / "backend" / "openapi.json").read_text(encoding="utf-8"))
    assert openapi["info"]["version"] == manifest_version

    frontend_pkg = json.loads((REPO_ROOT / "frontend" / "package.json").read_text(encoding="utf-8"))
    assert frontend_pkg["version"] == manifest_version


def test_env_example_documents_all_settings_fields() -> None:
    env_example = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    documented_vars = set(re.findall(r"^([A-Z][A-Z0-9_]*)=", env_example, flags=re.MULTILINE))

    expected_settings_vars = {field_name.upper() for field_name in Settings.model_fields}
    missing = sorted(expected_settings_vars - documented_vars)
    assert missing == [], f"Variables missing from .env.example: {missing}"
