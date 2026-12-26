from httpx import AsyncClient

from scholia import __version__
from scholia.core.auth import get_current_user_id
from scholia.core.config import Settings


async def test_health_endpoint_returns_expected_contract(client: AsyncClient) -> None:
    response = await client.get("/api/v1/health")

    assert response.status_code == 200
    assert "x-request-id" in response.headers
    assert response.json() == {
        "status": "ok",
        "version": __version__,
        "environment": "test",
        "checks": {
            "database": "not_configured",
            "qdrant": "not_configured",
            "embedding_config": "not_configured",
        },
    }


async def test_health_propagates_incoming_request_id_and_cors(client: AsyncClient) -> None:
    response = await client.get(
        "/api/v1/health",
        headers={
            "X-Request-ID": "custom-corr-id-99",
            "Origin": "http://localhost:5173",
        },
    )

    assert response.status_code == 200
    assert response.headers["x-request-id"] == "custom-corr-id-99"
    assert response.headers["access-control-allow-origin"] == "http://localhost:5173"


def test_get_current_user_id_returns_default_local_uuid() -> None:
    settings = Settings(app_env="test")
    assert get_current_user_id(settings) == settings.default_local_user_id
