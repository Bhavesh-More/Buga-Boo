# syntax=docker/dockerfile:1.7
# Image for api, worker and bootstrap. Multi-stage: build the venv with uv, ship it without uv.

FROM python:3.12.12-slim-bookworm AS build
COPY --from=ghcr.io/astral-sh/uv:0.11.23 /uv /uvx /bin/
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /app
COPY pyproject.toml uv.lock .python-version README.md LICENSE ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable

FROM python:3.12.12-slim-bookworm AS runtime
RUN apt-get update \
 && apt-get install -y --no-install-recommends git ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 && groupadd --system --gid 10001 bugaboo \
 && useradd --system --uid 10001 --gid bugaboo --home-dir /app --shell /usr/sbin/nologin bugaboo \
 && mkdir -p /app /data/traces /run/bugaboo/secrets /audit \
 && chown -R bugaboo:bugaboo /app /data /run/bugaboo /audit \
 && chmod 700 /run/bugaboo/secrets
COPY --from=build --chown=bugaboo:bugaboo /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
USER bugaboo
EXPOSE 8000
CMD ["python", "-m", "bugaboo.api"]
