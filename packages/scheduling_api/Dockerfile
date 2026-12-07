# syntax=docker/dockerfile:1
# Build from the repository root: docker build -f packages/scheduling_api/Dockerfile .
# The uv workspace shares one lockfile, so every member's pyproject.toml is mounted for
# resolution, but only this package and its dependencies are installed.

FROM python:3.15-slim-trixie AS build
COPY --from=ghcr.io/astral-sh/uv:0.11.7 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never
WORKDIR /app

# Third-party dependencies first: this layer is reused until uv.lock changes.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    --mount=type=bind,source=packages/scheduling_api/pyproject.toml,target=packages/scheduling_api/pyproject.toml \
    --mount=type=bind,source=packages/agent/pyproject.toml,target=packages/agent/pyproject.toml \
    uv sync --locked --no-dev --no-install-workspace --package scheduling-api

COPY packages/scheduling_api packages/scheduling_api
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    --mount=type=bind,source=packages/agent/pyproject.toml,target=packages/agent/pyproject.toml \
    uv sync --locked --no-dev --no-editable --package scheduling-api


FROM python:3.15-slim-trixie
RUN groupadd --system app \
    && useradd --system --gid app --no-create-home --home-dir /nonexistent app \
    && mkdir /data \
    && chown app:app /data
COPY --from=build --chown=app:app /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    API_HOST=0.0.0.0 \
    API_PORT=8000 \
    DATABASE_URL=sqlite+aiosqlite:////data/scheduling.db
USER app
WORKDIR /data
VOLUME ["/data"]
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"]
CMD ["python", "-m", "scheduling_api"]
