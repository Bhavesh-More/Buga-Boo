# syntax=docker/dockerfile:1.7
# decider: two pinned ONNX models on CPU. Build stage downloads, verifies and quantizes (needs
# network); runtime stage serves on an internal-only network and holds no secrets.

FROM python:3.12.12-slim-bookworm AS build
COPY --from=ghcr.io/astral-sh/uv:0.11.23 /uv /uvx /bin/
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /app
COPY pyproject.toml uv.lock .python-version README.md LICENSE ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --extra decider --extra decider-build --no-install-project
ARG NLI_REPO=MoritzLaurer/deberta-v3-base-zeroshot-v2.0
ARG NLI_REVISION=8e7e5af5983a0ddb1a5b45a38b129ab69e2258e8
ARG NLI_ONNX_SHA256=d46fa6c1addc598abd34af8651120291f51417ddfce45b9d5f70bc32d3efa81c
ARG INJ_REPO=protectai/deberta-v3-base-prompt-injection-v2
ARG INJ_REVISION=90c9989b1a342275dd0d1a95aad283c04e075671
ARG INJ_ONNX_SHA256=f0ea7f239f765aedbde7c9e163a7cb38a79c5b8853d3f76db5152172047b228c
COPY docker/decider/fetch_models.py docker/decider/quantize.py /build/
RUN /app/.venv/bin/python -I /build/fetch_models.py --role nli --repo "$NLI_REPO" \
      --revision "$NLI_REVISION" --onnx-sha256 "$NLI_ONNX_SHA256" --out /models \
 && /app/.venv/bin/python -I /build/fetch_models.py --role inj --repo "$INJ_REPO" \
      --revision "$INJ_REVISION" --onnx-sha256 "$INJ_ONNX_SHA256" --out /models
# fp32 on purpose: int8 (even MatMul-only) gave different answers on the container's CPU than on
# the host (a benign title scored 0.99 there, 0.01 here). The served file is the pinned file.
RUN /app/.venv/bin/python -I /build/quantize.py --models /models --keep-fp32
COPY src ./src
# A second sync without the decider-build extra removes `onnx` (uv sync is exact).
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --extra decider --no-editable

FROM python:3.12.12-slim-bookworm AS runtime
RUN groupadd --system --gid 10003 decider \
 && useradd --system --uid 10003 --gid decider --home-dir /app --shell /usr/sbin/nologin decider
COPY --from=build --chown=decider:decider /app/.venv /app/.venv
COPY --from=build --chown=decider:decider /models /models
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
USER decider
EXPOSE 8090
CMD ["python", "-m", "bugaboo.decider"]
