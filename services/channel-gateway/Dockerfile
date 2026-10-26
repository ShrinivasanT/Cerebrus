# Build context is the repo root (see docker-compose.yml): uv needs the whole workspace.
FROM ghcr.io/astral-sh/uv:0.9.5 AS uv

FROM python:3.12-slim
COPY --from=uv /uv /uvx /usr/local/bin/

ENV UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PYTHON_DOWNLOADS=never \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH"
WORKDIR /app

COPY . /app
RUN uv sync --frozen --no-dev --package channel-gateway

RUN useradd --system --uid 10001 --no-create-home app \
    && mkdir -p /var/lib/channel-gateway \
    && chown app /var/lib/channel-gateway
USER app

EXPOSE 8003
CMD ["uvicorn", "channel_gateway.main:app", "--host", "0.0.0.0", "--port", "8003"]
