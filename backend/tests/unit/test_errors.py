from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import BaseModel

from scholia.core.config import Settings
from scholia.core.errors import (
    PROBLEM_MEDIA_TYPE,
    BudgetExceededError,
    DuplicateDocumentError,
    EmbeddingConfigMismatchError,
    FileTooLargeError,
    InsufficientBibliographyError,
    InvalidPageRangeError,
    InvalidStateTransitionError,
    ResourceNotFoundError,
    ScholiaError,
    UnsupportedMediaTypeError,
)
from scholia.main import create_app


class SamplePayload(BaseModel):
    count: int


def _build_error_test_app() -> FastAPI:
    app = create_app(Settings(app_env="test"))

    @app.get("/test/insufficient-bibliography")
    async def raise_insufficient() -> None:
        raise InsufficientBibliographyError(
            "Selected topics lack active bibliography chunks.",
            meta={"uncovered_topic_ids": ["topic-1"]},
        )

    @app.get("/test/custom-override")
    async def raise_custom() -> None:
        raise ScholiaError(
            "Custom domain error",
            status_code=418,
            error_code="custom_teapot",
            title="Custom Teapot",
        )

    @app.post("/test/validate")
    async def validate_payload(payload: SamplePayload) -> dict[str, int]:
        return {"count": payload.count}

    @app.get("/test/boom")
    async def raise_boom() -> None:
        raise RuntimeError("sensitive internal crash")

    return app


async def test_domain_error_returns_rfc9457_problem_detail() -> None:
    app = _build_error_test_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get(
            "/test/insufficient-bibliography",
            headers={"X-Request-ID": "req-err-1"},
        )

    assert resp.status_code == 422
    assert resp.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
    body = resp.json()
    assert body == {
        "type": "https://scholia.local/errors/insufficient-bibliography",
        "title": "Insufficient Bibliography Coverage",
        "status": 422,
        "detail": "Selected topics lack active bibliography chunks.",
        "error_code": "insufficient_bibliography",
        "instance": "/test/insufficient-bibliography",
        "request_id": "req-err-1",
        "meta": {"uncovered_topic_ids": ["topic-1"]},
    }


async def test_custom_override_and_all_canonical_error_subclasses() -> None:
    subclasses = [
        (InvalidStateTransitionError("x"), 400, "invalid_state_transition"),
        (InvalidPageRangeError("x"), 400, "invalid_page_range"),
        (ResourceNotFoundError("x"), 404, "resource_not_found"),
        (DuplicateDocumentError("x"), 409, "duplicate_document_in_exam"),
        (FileTooLargeError("x"), 413, "file_too_large"),
        (UnsupportedMediaTypeError("x"), 415, "unsupported_media_type"),
        (BudgetExceededError("x"), 429, "budget_exceeded"),
        (EmbeddingConfigMismatchError("x"), 503, "embedding_config_mismatch"),
    ]
    for err, expected_status, expected_code in subclasses:
        assert err.status_code == expected_status
        assert err.error_code == expected_code

    app = _build_error_test_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/test/custom-override")

    assert resp.status_code == 418
    assert resp.json()["error_code"] == "custom_teapot"


async def test_validation_error_returns_rfc9457() -> None:
    app = _build_error_test_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post("/test/validate", json={"count": "not-an-int"})

    assert resp.status_code == 422
    assert resp.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
    body = resp.json()
    assert body["error_code"] == "validation_error"
    assert len(body["meta"]["errors"]) == 1


async def test_http_404_returns_rfc9457_resource_not_found() -> None:
    app = _build_error_test_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/api/v1/does-not-exist")

    assert resp.status_code == 404
    assert resp.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
    assert resp.json()["error_code"] == "resource_not_found"


async def test_unhandled_exception_returns_sanitized_500_rfc9457() -> None:
    app = _build_error_test_app()
    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://test",
    ) as client:
        resp = await client.get("/test/boom")

    assert resp.status_code == 500
    assert resp.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
    body = resp.json()
    assert body["error_code"] == "internal_server_error"
    assert "sensitive internal crash" not in body["detail"]
