# syntax=docker/dockerfile:1
# Build from the repository root: docker build -f packages/agent/Dockerfile .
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
    --mount=type=bind,source=packages/agent/pyproject.toml,target=packages/agent/pyproject.toml \
    --mount=type=bind,source=packages/scheduling_api/pyproject.toml,target=packages/scheduling_api/pyproject.toml \
    uv sync --locked --no-dev --no-install-workspace --package receptionist-agent

COPY packages/agent packages/agent
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    --mount=type=bind,source=packages/scheduling_api/pyproject.toml,target=packages/scheduling_api/pyproject.toml \
    uv sync --locked --no-dev --no-editable --package receptionist-agent


FROM python:3.15-slim-trixie
RUN groupadd --system app \
    && useradd --system --gid app --no-create-home --home-dir /nonexistent app
COPY --from=build --chown=app:app /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1
USER app
WORKDIR /app
# The VAD and turn-detector models ship inside their wheels, so nothing is downloaded
# at startup. In production mode the worker answers health checks on GET :8081/.
EXPOSE 8081
HEALTHCHECK --interval=15s --timeout=3s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8081/', timeout=2)"]
CMD ["python", "-m", "livekit.agents", "start", "/app/.venv/lib/python3.12/site-packages/receptionist/worker.py"]
