# syntax=docker/dockerfile:1
# Build context is the repo root: the API reads harness/ at run time to upload it to each VM.

FROM ghcr.io/astral-sh/uv:python3.13-bookworm-slim AS build
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app/api
# Dependencies first, in their own layer, so a code change does not reinstall them.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=api/uv.lock,target=uv.lock \
    --mount=type=bind,source=api/pyproject.toml,target=pyproject.toml \
    uv sync --frozen --no-dev --no-install-project
COPY api/pyproject.toml api/uv.lock ./
COPY api/app ./app
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev

# Same Python at the same path as the build stage, so the venv's interpreter links resolve.
FROM python:3.13-slim-bookworm
# ssh: collect_step copies model outputs from the GPU box (infra/gpu/collect.py) after each run.
RUN apt-get update && apt-get install -y --no-install-recommends openssh-client && rm -rf /var/lib/apt/lists/*
WORKDIR /app/api
COPY --from=build /app/api /app/api
COPY harness /app/harness
COPY infra/gpu/collect.py /app/infra/gpu/collect.py
ENV PATH="/app/api/.venv/bin:$PATH" PYTHONUNBUFFERED=1
EXPOSE 8000
# One worker: DBOS recovers pending workflows per process, and two would both resume them.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]
