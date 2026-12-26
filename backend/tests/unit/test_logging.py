import io
import json
import logging

from loguru import logger

from scholia.core.logging import (
    REDACTED_PLACEHOLDER,
    bind_log_context,
    clear_log_context,
    configure_logging,
    redact_secrets,
)


def test_redact_secrets_masks_all_sensitive_patterns() -> None:
    raw = (
        "openai=sk-proj-abc1234567890 "
        "anthropic=sk-ant-api03-secretkey999 "
        "gemini=AIzaSyA1234567890abcdef "
        "auth=Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig "
        "db=postgresql+psycopg://scholia:supersecret@postgres:5432/scholia"
    )
    sanitized = redact_secrets(raw)

    assert "sk-proj-abc1234567890" not in sanitized
    assert "sk-ant-api03-secretkey999" not in sanitized
    assert "AIzaSyA1234567890abcdef" not in sanitized
    assert "eyJhbGciOiJIUzI1NiJ9" not in sanitized
    assert "supersecret" not in sanitized
    assert f"Bearer {REDACTED_PLACEHOLDER}" in sanitized
    assert f"postgresql+psycopg://scholia:{REDACTED_PLACEHOLDER}@postgres:5432/scholia" in sanitized


def test_configure_logging_json_format_injects_context_and_redacts_extras() -> None:
    stream = io.StringIO()
    configure_logging(log_level="DEBUG", log_format="json", sink=stream)
    bind_log_context(
        request_id="req-123",
        job_id="job-456",
        exam_id="exam-789",
        owner_id="owner-001",
        agent_role="question_generator",
    )
    try:
        logger.bind(
            headers={"Authorization": "Bearer secret-token-xyz12345"},
            tags=["sk-live-secret1234567890", 42],
        ).info("Calling provider with AIzaSyAbCdEfGhIjKlMnOpQrStUv")
    finally:
        clear_log_context()

    payload = json.loads(stream.getvalue().strip())
    record = payload["record"]
    assert "AIzaSyAbCdEfGhIjKlMnOpQrStUv" not in record["message"]
    assert REDACTED_PLACEHOLDER in record["message"]
    assert record["extra"]["request_id"] == "req-123"
    assert record["extra"]["job_id"] == "job-456"
    assert record["extra"]["exam_id"] == "exam-789"
    assert record["extra"]["owner_id"] == "owner-001"
    assert record["extra"]["agent_role"] == "question_generator"
    assert record["extra"]["headers"]["Authorization"] == f"Bearer {REDACTED_PLACEHOLDER}"
    assert record["extra"]["tags"] == [REDACTED_PLACEHOLDER, 42]


def test_stdlib_logging_intercepted_into_loguru() -> None:
    stream = io.StringIO()
    configure_logging(log_level="INFO", log_format="pretty", sink=stream)

    stdlib_logger = logging.getLogger("uvicorn")
    stdlib_logger.info("Uvicorn started with db postgresql://user:secretpw@localhost:5432/db")

    output = stream.getvalue()
    assert "Uvicorn started" in output
    assert "secretpw" not in output
    assert REDACTED_PLACEHOLDER in output
