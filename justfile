set dotenv-load
set dotenv-filename := "api/.env"

default:
    @just --list

# Start Postgres and wait until it accepts connections.
db:
    docker compose -f infra/compose.yaml up -d --wait

# Run the API on :8000. One worker: DBOS and settlement assume a single process.
api: db
    cd api && uv run uvicorn app.main:app --reload

# Write openapi.json. Commit it after every endpoint change.
openapi:
    cd api && uv run python -c "import json; from app.main import app; print(json.dumps(app.openapi(), indent=1))" > ../openapi.json

# The web app on :5173, reading the example runs. ATELIER_RUNS_DIR names another folder that holds runs/.
web:
    cd web && pnpm install && pnpm dev

# Every suite. The API runs on SQLite, so nothing needs to be up.
test:
    cd api && uv run ruff check . && uv run pytest -q
    uvx pytest -q harness infra/gpu ci
    uvx --with jsonschema==4.26.0 pytest -q bundle
    cd web && pnpm install --frozen-lockfile && pnpm check

# Rewrite the example runs in fixtures/runs from bundle/examples.py, then validate and index them.
examples:
    uvx python bundle/examples.py fixtures/runs
    uvx --with jsonschema==4.26.0 python bundle/validate.py fixtures/runs/*/
    uvx python bundle/index.py fixtures/runs

# What CI runs for the Python side. godot must be on the PATH, because a skipped test fails it.
ci-python:
    #!/usr/bin/env bash
    set -euo pipefail
    (cd api && uv run ruff check . && uv run pytest -q)
    log="$(mktemp)"
    trap 'rm -f "$log"' EXIT
    uvx pytest -q -rs harness infra/gpu ci | tee "$log"
    if grep -q skipped "$log"; then echo "tests were skipped"; exit 1; fi
    uvx --with jsonschema==4.26.0 pytest -q bundle
    uvx --with jsonschema==4.26.0 python bundle/validate.py fixtures/runs/*/
    uvx python bundle/index.py fixtures/runs
    git diff --exit-code fixtures/runs/index.json

# What CI runs for the web app.
ci-web:
    #!/usr/bin/env bash
    set -euo pipefail
    cd web
    pnpm install --frozen-lockfile
    pnpm types
    git diff --exit-code src/bundle/schema.gen.ts
    pnpm check

# Both CI jobs, the way a pull request is checked.
ci: ci-python ci-web
