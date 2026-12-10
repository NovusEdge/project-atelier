set dotenv-load
set dotenv-filename := "api/.env"

default:
    @just --list

# Compose interpolates every service in compose.yaml, the deploy-only ones too, so the variables
# only those need get placeholders here. Only db starts.
laptop := "SITE_ADDRESS=localhost OWNER_PASSWORD=unused POSTGRES_PASSWORD=atelier"

# Start Postgres, wait until it accepts connections, and make sure the registry's database exists.
db:
    {{laptop}} docker compose -f infra/compose.yaml up -d --wait db
    {{laptop}} docker compose -f infra/compose.yaml exec -T db sh -c 'psql -U atelier -d atelier -tAc "SELECT 1 FROM pg_database WHERE datname = '"'"'atelier_registry'"'"'" | grep -q 1 || createdb -U atelier atelier_registry'

# Run the API on :8000. One worker: DBOS and settlement assume a single process.
api: db
    cd api && uv run uvicorn app.main:app --reload

# The API in registry mode on :8001. Point the web app at it with ATELIER_APPVIEW=http://127.0.0.1:8001.
registry: db
    cd api && MODE=registry DATABASE_URL=postgresql+psycopg://atelier:atelier@localhost:54329/atelier_registry MIRROR_DIR=../.mirror TAP_URL= uv run uvicorn app.main:app --reload --port 8001

# Write openapi.json. Commit it after every endpoint change.
openapi:
    cd api && uv run python -c "import json; from app.main import app; print(json.dumps(app.openapi(), indent=1))" > ../openapi.json

# The web app on :5173, reading the example runs. ATELIER_RUNS_DIR names another folder that holds runs/.
web:
    cd web && pnpm install && pnpm dev

# Every suite. The API runs on SQLite, so nothing needs to be up.
test:
    cd api && uv run ruff check . && uv run pytest -q
    uvx pytest -q harness infra/gpu ci verify
    uvx --with jsonschema==4.26.0 pytest -q bundle
    cd web && pnpm install --frozen-lockfile && pnpm check
    just e2e

# Rewrite the example runs in fixtures/runs from bundle/examples.py, and the run the bundle writer
# writes from api/tests/golden.py, then validate them, run the evidence gate over them and index them.
examples:
    uvx python bundle/examples.py fixtures/runs
    cd api && db=$(mktemp -d) && DATABASE_URL="sqlite:///$db/golden.db" uv run python -m tests.golden ../fixtures/runs; status=$?; rm -rf "$db"; exit $status
    uvx --with jsonschema==4.26.0 python bundle/validate.py fixtures/runs/*/
    uvx python -m verify fixtures/runs/*/
    uvx python bundle/index.py fixtures/runs

# Rewrite the site's /docs pages from publish/docs/design.md and governance.md. publish/test_docs_pages.py fails when they are stale.
docs-pages:
    uvx --with markdown-it-py python publish/docs_pages.py

# Publish an example run through a local PLC directory and PDS into the registry. Needs Node.
e2e:
    cd e2e && pnpm install --frozen-lockfile
    cd api && uv run pytest -q tests_e2e

# A local PLC directory and PDS with a publisher and a node account, for trying the publish flow by hand.
devnet:
    cd e2e && pnpm install --frozen-lockfile && node network.mjs

# What CI runs for the Python side. godot must be on the PATH, because a skipped test fails it.
ci-python:
    #!/usr/bin/env bash
    set -euo pipefail
    (cd api && uv run ruff check . && uv run pytest -q)
    # web/src/api/schema.gen.ts is generated from openapi.json, so the file must match the API.
    just openapi
    git diff --exit-code openapi.json
    log="$(mktemp)"
    trap 'rm -f "$log"' EXIT
    uvx pytest -q -rs harness infra/gpu ci verify | tee "$log"
    if grep -q skipped "$log"; then echo "tests were skipped"; exit 1; fi
    # The gate also runs in a workspace, on whatever Python its image has. 3.8 is the floor.
    uvx --python 3.8 pytest -q verify
    uvx --python 3.8 pytest -q harness/test_guard.py harness/test_atelier.py
    uvx --with jsonschema==4.26.0 pytest -q bundle
    uvx --with jsonschema==4.26.0 python bundle/validate.py fixtures/runs/*/
    uvx python -m verify fixtures/runs/*/
    uvx python bundle/index.py fixtures/runs
    git diff --exit-code fixtures/runs/index.json

# What CI runs for the web app.
ci-web:
    #!/usr/bin/env bash
    set -euo pipefail
    cd web
    pnpm install --frozen-lockfile
    pnpm types
    pnpm lex
    git diff --exit-code src/bundle/schema.gen.ts src/api/schema.gen.ts src/lexicons
    # diff does not see a lexicon added without its generated modules, which are untracked. Only
    # untracked files count: in a snapshot under publish/prove.sh every file is staged and none
    # is committed, so git status would list them all.
    test -z "$(git ls-files --others --exclude-standard src/lexicons)"
    pnpm check

# Every CI job, the way a pull request is checked.
ci: ci-python ci-web e2e
