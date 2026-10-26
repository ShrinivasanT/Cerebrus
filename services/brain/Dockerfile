# Build context is the repo root (see docker-compose.yml): uv needs the whole workspace.
# One image, two commands: `python -m brain.worker` (default) and `python -m brain.scheduler`.
FROM ghcr.io/astral-sh/uv:0.9.5 AS uv

FROM python:3.12-slim
COPY --from=uv /uv /uvx /usr/local/bin/

ENV UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PYTHON_DOWNLOADS=never \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH"
WORKDIR /app

# The whole repo, which includes infra/demo/ (the default DEMO_DRIVE_MANIFEST lives at
# /app/infra/demo/drive/manifest.json). .dockerignore does not exclude infra/.
COPY . /app
RUN uv sync --frozen --no-dev --package brain

# /var/lib/brain holds the fake-Drive overlay state (the `brain_state` volume mounts here).
RUN useradd --system --uid 10001 --no-create-home app \
    && mkdir -p /var/lib/brain \
    && chown app /var/lib/brain
USER app

# Worker and scheduler both serve /healthz and /readyz here (internal only).
EXPOSE 8001
CMD ["python", "-m", "brain.worker"]
