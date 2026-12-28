# syntax=docker/dockerfile:1.7

FROM python:3.12-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

FROM base AS builder

COPY --from=ghcr.io/astral-sh/uv:0.6.14 /uv /uvx /bin/

COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project

COPY src ./src
COPY scripts ./scripts
COPY alembic.ini ./alembic.ini
COPY alembic ./alembic
RUN uv sync --locked --no-dev --no-editable

FROM base AS runtime

RUN groupadd --system scholia \
    && useradd --system --gid scholia --create-home scholia \
    && mkdir -p /data/storage \
    && chown -R scholia:scholia /app /data/storage

COPY --from=builder --chown=scholia:scholia /app/.venv /app/.venv
COPY --from=builder --chown=scholia:scholia /app/src /app/src
COPY --from=builder --chown=scholia:scholia /app/scripts /app/scripts
COPY --from=builder --chown=scholia:scholia /app/alembic.ini /app/alembic.ini
COPY --from=builder --chown=scholia:scholia /app/alembic /app/alembic

USER scholia

EXPOSE 8000

CMD ["sh", "-c", "alembic upgrade head && exec uvicorn scholia.main:create_app --factory --host 0.0.0.0 --port 8000 --workers 1"]
