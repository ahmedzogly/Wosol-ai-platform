#!/usr/bin/env bash
# =====================================================================
# scripts/local_quickstart.sh · WP-5.3
# تشغيل المنصة محلياً في أمر واحد: بيئة تفاعلية → قاعدة البيانات → المخطط
# والبذور → فحص صحة → فحص CORS → طباعة العناوين وأمر البوابة الذهبية.
#
#   bash scripts/local_quickstart.sh              # تفاعلي
#   bash scripts/local_quickstart.sh --yes        # بلا أسئلة (بيانات العرض)
#   bash scripts/local_quickstart.sh --no-frontend
# =====================================================================
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

TS="$(date +%Y%m%d-%H%M%S)"
LOG_DIR="$ROOT/.quickstart"; mkdir -p "$LOG_DIR"
LOG="$LOG_DIR/quickstart-$TS.log"
ASSUME_YES=0; WITH_FRONTEND=1; WITH_DOCKER=0
for arg in "$@"; do
  case "$arg" in
    --yes|-y) ASSUME_YES=1 ;;
    --no-frontend) WITH_FRONTEND=0 ;;
    --docker) WITH_DOCKER=1 ;;
    -h|--help) sed -n '2,12p' "$0"; exit 0 ;;
  esac
done

ok()   { printf '\033[32m✅ %s\033[0m\n' "$*" | tee -a "$LOG"; }
warn() { printf '\033[33m⚠️  %s\033[0m\n' "$*" | tee -a "$LOG"; }
die()  { printf '\033[31m❌ %s\033[0m\n' "$*" | tee -a "$LOG"; exit 1; }
step() { printf '\n\033[1;36m▶ %s\033[0m\n' "$*" | tee -a "$LOG"; }
ask()  { # ask "<prompt>" "<default>" ; echoes value
  local prompt="$1" default="${2:-}" answer=""
  if [ "$ASSUME_YES" = "1" ] || [ ! -t 0 ]; then echo "$default"; return; fi
  read -r -p "  $prompt [$default]: " answer || true
  echo "${answer:-$default}"
}
randkey() { python3 -c 'import base64,os;print(base64.b64encode(os.urandom(32)).decode())'; }
randtoken() { python3 -c 'import secrets;print(secrets.token_urlsafe(32))'; }
randhex() { python3 -c 'import secrets;print(secrets.token_hex(32))'; }

need() { command -v "$1" >/dev/null 2>&1 || die "الأمر المطلوب غير مثبّت: $1"; }
need python3

echo "سجل التشغيل: $LOG"

# ---------------------------------------------------------------- 1) البيئة
step "1/6 · تهيئة ملف البيئة"
if [ -f infra/.env ] && [ "$ASSUME_YES" = "0" ]; then
  overwrite="$(ask "infra/.env موجود — أستبدله؟ (y/n)" "n")"
  if [ "$overwrite" != "y" ]; then ok "استخدام infra/.env الحالي"; fi
fi
if [ ! -f infra/.env ] || [ "$ASSUME_YES" = "1" ]; then
  pg_pass="$(ask "كلمة مرور Postgres" "sovereign_dev_$(python3 -c 'import secrets;print(secrets.token_hex(4))')")"
  emb_model="$(ask "نموذج التضمين (768=embeddinggemma-300m | 1024=BGE-M3)" "embeddinggemma-300m")"
  langfuse_public="pk-lf-$(randtoken)"
  langfuse_secret="sk-lf-$(randtoken)"
  langfuse_admin_password="$(randtoken)"
  langfuse_nextauth_secret="$(randtoken)"
  langfuse_salt="$(randtoken)"
  langfuse_encryption_key="$(randhex)"
  case "$emb_model" in
    *BGE*|*bge*) emb_dim=1024 ;;
    *) emb_dim=768 ;;
  esac
  cat > infra/.env <<ENVFILE
# أُنشئ تلقائياً بواسطة scripts/local_quickstart.sh — لا ترفعه إلى git.
POSTGRES_DB=sovereign
POSTGRES_USER=sovereign_app
POSTGRES_PASSWORD=$pg_pass
API_HOST_PORT=8420
PUBLIC_PORT=8080
PUBLIC_HOST=localhost

APP_ENV=development
DEMO_AUTH_ENABLED=true
EGRESS_MODE=air_gapped
CORS_ORIGINS=http://localhost:8080,http://127.0.0.1:8080,http://localhost:8420,http://127.0.0.1:8420,http://localhost:4173,http://localhost:5173

PROVIDER_KEY_ENC_KEY=$(randkey)
EMBEDDING_MODEL=$emb_model
EMBEDDING_DIM=$emb_dim

# Keycloak (enterprise-full فقط) — اتركه فارغاً لتعطيل OIDC
KC_ADMIN_USER=admin
KC_ADMIN_PASSWORD=
OIDC_ISSUER=
OIDC_AUDIENCE=sovereign-api
OIDC_JWKS_URL=

# Langfuse: project keys and server secrets are generated locally; never logged.
LANGFUSE_HOST=http://localhost:3001
LANGFUSE_PUBLIC_KEY=$langfuse_public
LANGFUSE_SECRET_KEY=$langfuse_secret
LANGFUSE_NEXTAUTH_SECRET=$langfuse_nextauth_secret
LANGFUSE_SALT=$langfuse_salt
LANGFUSE_ENCRYPTION_KEY=$langfuse_encryption_key
LANGFUSE_ADMIN_EMAIL=admin@example.invalid
LANGFUSE_ADMIN_NAME=Wosol-Admin
LANGFUSE_ADMIN_PASSWORD=$langfuse_admin_password
LANGFUSE_INIT_ORG_ID=wosol-local
LANGFUSE_INIT_ORG_NAME=Wosol-Local
LANGFUSE_INIT_PROJECT_ID=wosol-local
LANGFUSE_INIT_PROJECT_NAME=Wosol-Local

VLLM_MODEL_DIR=
VLLM_MODEL_NAME=sovereign-local
KEYCLOAK_REALM_FILE=realm-dev.json
ENVFILE
  chmod 600 infra/.env
  ok "أُنشئ infra/.env (صلاحيات 600) مع مفاتيح Langfuse مولّدة محلياً — لا تُطبع الأسرار"
fi
set -a; . infra/.env; set +a
ok "EMBEDDING=$EMBEDDING_MODEL (${EMBEDDING_DIM} بعداً) · EGRESS_MODE=$EGRESS_MODE"

# ------------------------------------------------------- 2) وضع Docker؟
if [ "$WITH_DOCKER" = "1" ]; then
  need docker
  step "2/6 · تشغيل الحاويات (sovereign-lite)"
  docker compose --env-file "$ROOT/infra/.env" --profile sovereign-lite up -d --build 2>&1 | tee -a "$LOG" || die "فشل docker compose"
  ok "الحاويات تعمل"
else
  # -------------------------------------------------- 2) قاعدة البيانات
  step "2/6 · قاعدة البيانات (بلا Docker)"
  if ! pg_isready -h 127.0.0.1 -p 55432 >/dev/null 2>&1; then
    if [ -x scripts/pg_dev.sh ]; then
      bash scripts/pg_dev.sh 2>&1 | tee -a "$LOG" || die "فشل تشغيل Postgres المحلي"
    else
      die "لا Postgres على 127.0.0.1:55432 — ثبّت Postgres 16 أو استخدم --docker"
    fi
  fi
  ok "Postgres جاهز على 127.0.0.1:55432"

  # ------------------------------------------------- 3) المخطط والبذور
  step "3/6 · المخطط والترحيلات والبذور"
  DSN="postgresql://postgres@127.0.0.1:55432/sovereign"
  psql "$DSN" -q -v ON_ERROR_STOP=1 -f contracts/db_schema.sql >>"$LOG" 2>&1 \
    && ok "المخطط الأساسي" || warn "المخطط موجود مسبقاً (تجاهل)"
  for mig in infra/migrations/*.sql; do
    [ -e "$mig" ] || continue
    psql "$DSN" -q -f "$mig" >>"$LOG" 2>&1 && ok "ترحيل $(basename "$mig")" || warn "تخطّي $(basename "$mig")"
  done
  psql "$DSN" -q -f infra/seed.sql >>"$LOG" 2>&1 && ok "البذور" || warn "البذور موجودة مسبقاً"
  doc_count="$(psql "$DSN" -tAc "select count(*) from documents" 2>/dev/null | tr -d '[:space:]')"
  [ -n "$doc_count" ] && ok "مستندات في القاعدة: $doc_count"
fi

# --------------------------------------------------------- 4) تشغيل الـ API
step "4/6 · تشغيل الواجهة البرمجية"
API_URL="http://localhost:${API_HOST_PORT:-8420}"
if curl -sf "$API_URL/healthz" >/dev/null 2>&1; then
  ok "الـ API يعمل مسبقاً على $API_URL"
else
  ( cd backend && DATABASE_DSN="postgresql://postgres@127.0.0.1:55432/sovereign" \
      setsid nohup python3 -m uvicorn app:app --host 0.0.0.0 --port "${API_HOST_PORT:-8420}" \
      > "$LOG_DIR/api.log" 2>&1 < /dev/null & )
  for _ in $(seq 1 30); do
    sleep 1
    curl -sf "$API_URL/healthz" >/dev/null 2>&1 && break
  done
  curl -sf "$API_URL/healthz" >/dev/null 2>&1 \
    && ok "الـ API يستجيب على $API_URL" \
    || die "الـ API لم يستجب — راجع $LOG_DIR/api.log"
fi

# --------------------------------------------------------- 5) الواجهة/web
step "5/6 · الواجهة"
if [ "$WITH_FRONTEND" = "1" ]; then
  if [ -f frontend/dist/index.html ]; then
    ( cd frontend && API_INTERNAL_URL="http://127.0.0.1:${API_HOST_PORT:-8420}" \
        setsid nohup npx vite preview --host 0.0.0.0 --port 4173 \
        > "$LOG_DIR/frontend.log" 2>&1 < /dev/null & )
    sleep 4
    ok "واجهة البناء الإنتاجي على http://localhost:4173"
  else
    warn "لا يوجد frontend/dist — نفّذ: cd frontend && npm ci && npm run build"
  fi
fi

# ------------------------------------------------ 6) فحوص الصحة و CORS
step "6/6 · فحوص الصحة و CORS"
J="python3 -c 'import json,sys;d=json.load(sys.stdin);print(json.dumps(d,ensure_ascii=False)[:120])'"
health="$(curl -sf "$API_URL/healthz")" && ok "/healthz → $health" || die "/healthz فشل"
providers="$(curl -sf -H 'X-Demo-User: auditor' "$API_URL/v1/admin/providers")" \
  && ok "/v1/admin/providers → $(printf '%s' "$providers" | head -c 100)…" \
  || warn "/v1/admin/providers يحتاج دور auditor (DEMO_AUTH_ENABLED)"

UI_ORIGIN="http://localhost:${PUBLIC_PORT:-8080}"
if [ "$WITH_FRONTEND" = "1" ] && [ -f frontend/dist/index.html ]; then
  UI_ORIGIN="http://localhost:4173"
fi
preflight="$(curl -s -o /dev/null -w '%{http_code}' -X OPTIONS "$API_URL/v1/search" \
  -H "Origin: $UI_ORIGIN" -H 'Access-Control-Request-Method: POST' \
  -H 'Access-Control-Request-Headers: content-type,x-demo-user')"
[ "$preflight" = "200" ] && ok "CORS: الواجهة ($UI_ORIGIN) تستطيع نداء /v1" \
  || warn "CORS preflight أعاد $preflight — أضف $UI_ORIGIN إلى CORS_ORIGINS في infra/.env"

# ------------------------------------------------------------------ ختام
cat <<SUMMARY | tee -a "$LOG"

────────────────────────────────────────────────────────────────
  وصول | Wosol AI — جاهزة محلياً
────────────────────────────────────────────────────────────────
  الواجهة البرمجية : $API_URL          (توثيق: $API_URL/docs)
  الواجهة العربية  : http://localhost:4173   (أو http://localhost:${PUBLIC_PORT:-8080} مع Docker)
  الصحة            : $API_URL/healthz
  المستخدمون التجريبيون: hr-admin · fin-user · legal-user · auditor
                        (ترويسة X-Demo-User — للتطوير فقط)

  بوابة الجودة (golden-live):
    DATABASE_DSN=postgresql://postgres@127.0.0.1:55432/sovereign \\
      python3 golden_set/runner_rc2a.py --gate golden-live

  بوابة الدخان (بلا إنترنت):
    DATABASE_DSN=postgresql://postgres@127.0.0.1:55432/sovereign_test \\
      python3 golden_set/runner_rc2a.py --gate smoke-offline

  الاختبارات:
    ( cd backend && DATABASE_DSN=postgresql://postgres@127.0.0.1:55432/sovereign_test \\
        python3 -m pytest )

  السجلات: $LOG_DIR
────────────────────────────────────────────────────────────────
SUMMARY
