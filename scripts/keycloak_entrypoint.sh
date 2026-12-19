#!/bin/sh
set -eu

app_env=$(printf '%s' "${APP_ENV:-development}" | tr '[:upper:]' '[:lower:]')
realm_file=${KEYCLOAK_REALM_FILE:-realm-prod.json}

case "$realm_file" in
  realm-dev.json|realm-prod.json) ;;
  *) printf '%s\n' 'Refusing to start Keycloak: invalid KEYCLOAK_REALM_FILE.' >&2; exit 78 ;;
esac

if [ "$app_env" = production ] && [ "$realm_file" != realm-prod.json ]; then
  printf '%s\n' 'Refusing to start Keycloak: development realm is forbidden in production.' >&2
  exit 78
fi

is_weak_password() {
  normalized=$(printf '%s' "$1" | tr '[:upper:]' '[:lower:]' | tr -cd '[:alnum:]')
  case "$normalized" in
    ''|admin|admin123|dev|demo|devonlychange123|changeme*|changethis*|postgres|password|root|test|example|replacewith*|setastrong*|setyourpassword*|yourpassword*|yoursecret*|yourstrongpassword*) return 0 ;;
    *) return 1 ;;
  esac
}

if [ "$app_env" = production ]; then
  for credential in "${KC_BOOTSTRAP_ADMIN_PASSWORD:-}" "${KC_DB_PASSWORD:-}"; do
    if is_weak_password "$credential"; then
      printf '%s\n' 'Refusing to start Keycloak: default or weak credentials are forbidden in production.' >&2
      exit 78
    fi
  done
fi

exec /opt/keycloak/bin/kc.sh start-dev --http-enabled=true --hostname-strict=false --import-realm
