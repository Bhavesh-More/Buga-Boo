# syntax=docker/dockerfile:1.7
# Base image for test runs. Containers from it are started by the worker with:
#   --network none, CPU/memory/pids caps, a wall-clock timeout, no env secrets,
#   --read-only root, and a single writable bind mount at /workspace (see sandbox/runner.py).
FROM python:3.12.12-slim-bookworm
COPY --from=ghcr.io/astral-sh/uv:0.11.23 /uv /usr/local/bin/uv
RUN uv pip install --system --no-cache \
      pytest==8.4.2 pytest-json-report==1.5.0 pytest-timeout==2.4.0 ruff==0.14.0 \
 && rm /usr/local/bin/uv \
 && groupadd --system --gid 10002 sandbox \
 && useradd --system --uid 10002 --gid sandbox --home-dir /workspace --shell /usr/sbin/nologin sandbox \
 && mkdir -p /workspace && chown sandbox:sandbox /workspace
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /workspace
USER sandbox
CMD ["python", "-m", "pytest", "-q"]
