# syntax=docker/dockerfile:1
# Build context is the repo root: the API reads harness/ and verify/ at run time to upload them
# to each VM, and runs verify/ itself when a run settles.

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

# box.py, the one script that talks to Verda, runs from a venv of its own: the API never imports the SDK.
FROM build AS gpu-box
RUN --mount=type=cache,target=/root/.cache/uv \
    uv venv /opt/gpu-box && uv pip install --python /opt/gpu-box/bin/python verda==1.25.0

# Same Python at the same path as the build stage, so the venv's interpreter links resolve.
FROM python:3.13-slim-bookworm AS api-node
# ssh and ssh-keygen: the GPU box's life cycle and collect_step reach the box over ssh.
RUN apt-get update && apt-get install -y --no-install-recommends openssh-client && rm -rf /var/lib/apt/lists/*
WORKDIR /app/api
COPY --from=build /app/api /app/api
COPY harness /app/harness
COPY verify /app/verify
# app/net reads the bundle validator, the lexicons and the trusted-node list from beside the API.
COPY bundle/validate.py bundle/index.py /app/bundle/
COPY bundle/schema /app/bundle/schema
COPY lexicons /app/lexicons
COPY network /app/network
# collect_step runs collect.py; the GPU box's life cycle runs box.py and sends the rest to each new box.
COPY --from=gpu-box /opt/gpu-box /opt/gpu-box
COPY infra/gpu /app/infra/gpu
# Each new sandbox VM is brought up by sending it this script.
COPY infra/sandbox/vm-up.sh /app/infra/sandbox/vm-up.sh
ENV PATH="/app/api/.venv/bin:$PATH" PYTHONUNBUFFERED=1
EXPOSE 8000
# One worker: DBOS recovers pending workflows per process, and two would both resume them.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]

FROM node:26-slim AS web
WORKDIR /app/web
COPY web/package.json web/pnpm-lock.yaml web/pnpm-workspace.yaml ./
# Node 26 ships no corepack, so the pnpm that package.json names is installed with npm.
RUN npm install --global "$(node -p "require('./package.json').packageManager")"
RUN --mount=type=cache,target=/root/.local/share/pnpm/store pnpm install --frozen-lockfile
COPY web ./
RUN pnpm build && node scripts/check-dist.mjs

# The registry serves the web app from its own origin, which is also the OAuth client's id.
FROM api-node AS api-registry
COPY --from=web /app/web/dist /app/web
