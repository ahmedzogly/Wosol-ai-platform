#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${ENV_FILE:-$ROOT/infra/.env}"

if [[ ! -f "$ENV_FILE" ]]; then
  echo "Missing environment file: $ENV_FILE" >&2
  exit 2
fi

# Reuses the same SQL mounted at initdb; stdin also works before the volume is recreated.
docker compose --env-file "$ENV_FILE" --profile sovereign-lite exec -T postgres \
  sh -ec 'exec psql --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" -v ON_ERROR_STOP=1' \
  < "$ROOT/infra/postgres/00_enterprise_databases.sql"

echo "Enterprise databases ensured: keycloak, langfuse"
