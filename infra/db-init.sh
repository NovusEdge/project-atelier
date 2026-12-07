#!/bin/sh
# Runs on a new db-data volume only. A volume that `just db` made, or that predates this script,
# has no registry role; infra/README.md (Postgres) makes it once.
# With REGISTRY_DB_PASSWORD set (network.yaml sets it), the registry gets a role of its own that
# owns its database, where DBOS makes its schema. No role but the superuser may connect to the
# node's database.
if [ -n "${REGISTRY_DB_PASSWORD:-}" ]; then
	psql -v ON_ERROR_STOP=1 -v pw="$REGISTRY_DB_PASSWORD" -U "$POSTGRES_USER" -d "$POSTGRES_DB" <<'SQL'
CREATE ROLE registry LOGIN PASSWORD :'pw';
CREATE DATABASE atelier_registry OWNER registry;
REVOKE CONNECT ON DATABASE atelier FROM PUBLIC;
SQL
else
	psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" <<'SQL'
CREATE DATABASE atelier_registry;
REVOKE CONNECT ON DATABASE atelier FROM PUBLIC;
SQL
fi
