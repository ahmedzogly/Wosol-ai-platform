#!/usr/bin/env bash
# scripts/pg_dev.sh — إعادة تهيئة PostgreSQL للتطوير (المجلدات تحت .cache غير محفوظة).
# الاستخدام: bash scripts/pg_dev.sh [--force]
set -euo pipefail
PG=/home/user/.cache/pgsrv/bin
DATA=/home/user/.cache/pgdata
PORT=55432
ROOT="$(cd "$(dirname "$0")/.." && pwd)"

if [ ! -x "$PG/pg_ctl" ]; then
  echo "✗ PostgreSQL غير مبني في $PG — أعد البناء من المصدر أولاً (انظر docs/SIGN_OFF_rc2a.md §5)" >&2
  exit 1
fi

if [ "${1:-}" = "--force" ] && [ -d "$DATA" ]; then
  "$PG/pg_ctl" -D "$DATA" stop -m fast 2>/dev/null || true
  rm -rf "$DATA"
fi

if [ ! -d "$DATA" ]; then
  echo "→ initdb (UTF8 إلزامي: أي نص عربي يفشل مع SQL_ASCII)"
  "$PG/initdb" -D "$DATA" -U postgres --auth=trust --encoding=UTF8 --locale=C >/dev/null
fi

"$PG/pg_ctl" -D "$DATA" -o "-k /tmp -p $PORT -c listen_addresses=127.0.0.1" -l /tmp/pg.log start >/dev/null 2>&1 || true
sleep 1
for db in sovereign sovereign_test; do
  "$PG/psql" -h 127.0.0.1 -p $PORT -U postgres -d postgres -tAc \
    "SELECT 1 FROM pg_database WHERE datname='$db'" | grep -q 1 || \
    "$PG/psql" -h 127.0.0.1 -p $PORT -U postgres -d postgres -q -c "CREATE DATABASE $db"
  # المخطط غير idempotent: لا يُطبَّق إلا على قاعدة فارغة (وإلا فشل "type already exists")
  if ! "$PG/psql" -h 127.0.0.1 -p $PORT -U postgres -d "$db" -tAc \
      "SELECT 1 FROM pg_type WHERE typname='sovereignty_tier'" | grep -q 1; then
    "$PG/psql" -h 127.0.0.1 -p $PORT -U postgres -d "$db" -q -v ON_ERROR_STOP=1 -f "$ROOT/contracts/db_schema.sql"
  fi
  for mig in "$ROOT"/infra/migrations/*.sql; do
    [ -e "$mig" ] && "$PG/psql" -h 127.0.0.1 -p $PORT -U postgres -d "$db" -q -v ON_ERROR_STOP=1 -f "$mig"
  done
done
"$PG/psql" -h 127.0.0.1 -p $PORT -U postgres -d sovereign -q -v ON_ERROR_STOP=1 -f "$ROOT/infra/seed.sql"
echo "✅ PostgreSQL جاهز على 127.0.0.1:$PORT (sovereign + sovereign_test)"
