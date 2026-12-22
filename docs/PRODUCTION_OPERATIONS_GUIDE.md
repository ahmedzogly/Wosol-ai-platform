# دليل التشغيل الإنتاجي — وصول | Wosol AI (`v1.1.0`)

> هذا الدليل موجّه لفريق التشغيل والبنية التحتية في البيئات المؤسسية. جميع أسرار التشغيل تُدار عبر `infra/.env` (بصلاحيات `600` ومستثنى من Git) أو مخزن الأسرار المؤسسي؛ **ممنوع** إدراج كلمات مرور أو مفاتيح حقيقية في ملفات Compose أو Git أو سجلات الأوامر.
>
> **مرجعيات مكمّلة:** [`docs/SECRETS_AND_KEK_ROTATION.md`](SECRETS_AND_KEK_ROTATION.md) · [`docs/EGRESS_ALLOWLIST.md`](EGRESS_ALLOWLIST.md) · [`docs/EDGE_NGINX_TLS.md`](EDGE_NGINX_TLS.md) · [`docs/LOCAL_RUNBOOK.md`](LOCAL_RUNBOOK.md) · [`docs/OPENAPI_V1.1_ADDENDUM.yaml`](OPENAPI_V1.1_ADDENDUM.yaml).

---

## 1. أوضاع التشغيل والإقلاع بأمر واحد

| الوضع | الخدمات | الشبكات | المتطلبات |
|---|---|---|---|
| `sovereign-lite` | `postgres`, `redis`, `api`, `frontend` | `internal` (`internal: true`) | CPU فقط (`4/4`) |
| `enterprise-full` | `postgres`, `redis`, `keycloak`, `langfuse`, `api`, `frontend`, `nginx` | `internal` لجميع الخدمات + `edge` لـ`nginx` وحدها | CPU فقط (`7/7`) — TLS 1.3 على منفذ المضيف `${EDGE_PORT:-8443}:443` |
| `gpu-local` | `postgres`, `redis`, `api`, `frontend`, `vllm`, `ocr-local`, `reranker-local` | `internal` (`internal: true`) | NVIDIA GPU + أوزان محلية في `./models` (`7/7`) |

> **إصلاح شبكة الدخول في `WP-8`:** ترتبط خدمة `nginx` وحدها بشبكة `edge` (`driver: bridge` غير `internal: true`) إلى جانب `internal`، بحيث يُنشر المنفذ `443` على المضيف (`127.0.0.1:${EDGE_PORT:-8443}:443`) بأمر Compose واحد دون الحاجة لشبكة مؤقتة مثل `p1-host-access`. وتبقى `postgres` و`redis` و`keycloak` و`langfuse` و`api` و`frontend` وخدمات GPU معزولة داخل `internal: true` حصراً.

### 1.1 التحقق قبل الإقلاع
```bash
# 1) تجهيز ملف البيئة (لا تستبدل ملفاً قائماً)
test -f infra/.env || cp infra/.env.example infra/.env
chmod 600 infra/.env

# 2) شهادات TLS لـ Nginx (تطوير فقط؛ في الإنتاج استخدم شهادات PKI المعتمدة وفق docs/EDGE_NGINX_TLS.md)
sh scripts/gen_dev_certs.sh

# 3) فحص بنية Compose، النظافة، وعدم تتبّع أسرار أو ملفات تالفة
python3 scripts/validate_compose.py
python3 scripts/check_repo_hygiene.py
docker compose --env-file infra/.env --profile enterprise-full config --quiet
```
> **مهلة المحادثة (`CHAT_TIMEOUT_S`):** اضبط `CHAT_TIMEOUT_S` في `infra/.env` بما يلائم زمن استجابة المزوّد (الافتراضي `45s`، النطاق المسموح `5..120s`). تحافظ `infra/nginx/nginx.conf` على مهلة قراءة وإرسال `150s` لمسارَي `/api/v1/chat` و`/api/v1/chat/stream` لضمان بقاء `proxy_read_timeout > CHAT_TIMEOUT_S` دائماً بهامش أمان `30s`، مع إبقاء بقية المسارات على مهل محكمة (`60s`).

### 1.2 إقلاع `enterprise-full` (الإنتاج — افتراضي `realm-prod.json`)
```bash
DEPLOYMENT_PROFILE=enterprise-full APP_ENV=production \
  docker compose --env-file infra/.env --profile enterprise-full up -d --build
```
لبيئة التطوير فقط (يُرفض تلقائياً عند `APP_ENV=production`):
```bash
KEYCLOAK_REALM_FILE=realm-dev.json DEPLOYMENT_PROFILE=enterprise-full \
  docker compose --env-file infra/.env --profile enterprise-full up -d --build
```
ملاحظات إنتاجية إلزامية:
- `APP_ENV=production` يفعّل `security_boot.run_startup_guard` (يفشل فوراً بـ`exit 78` عند `DEMO_AUTH_ENABLED=true` أو مفتاح `PROVIDER_KEY_ENC_KEY` ضعيف أو غياب `OIDC_ISSUER` أو كلمات مرور افتراضية).
- `APP_ENV=production` يفرض تلقائياً `REQUIRE_EXPORT_HITL=true` وإلزام `message_id` في `POST /v1/export` (`422` عند غيابه، `403` دون موافقة HITL صالحة).
- بعد الإقلاع تحقّق من صحة الخدمات السبع:
```bash
docker compose --env-file infra/.env --profile enterprise-full ps
curl -kfsS https://127.0.0.1:${EDGE_PORT:-8443}/healthz
```

### 1.3 إقلاع `gpu-local` (خدمات GPU المعزولة)
```bash
# ضع أوزان النماذج مسبقاً في ./models (HF_HUB_OFFLINE=1 وTRANSFORMERS_OFFLINE=1)
docker compose --env-file infra/.env --profile gpu-local up -d
```
- يضم `vllm` (`8000`) و`ocr-local` (`8091`) و`reranker-local` (`8092`) بلا أي منافذ منشورة على المضيف.
- اضبط `OCR_LOCAL_URL=http://ocr-local:8091` و`RERANK_LOCAL_URL=http://reranker-local:8092` داخل `infra/.env` عند تفعيلها.
- لتصدير حزمة أوفلاين متضمنة صور OCR/Reranker المحلية: `INCLUDE_GPU_EXTRAS=1 ./scripts/offline_bundle.sh export`.

### 1.4 إقلاع الوضع المقيّد بالخروج (`restricted` / `egypt_sovereign`)
```bash
# يشترط وجود شبكة خارجية مهيأة مسبقاً ومرتبطة بجدار ناري يفرض EGRESS_ALLOWLIST على TCP/443 فقط
EGRESS_MODE=restricted docker compose --env-file infra/.env \
  -f docker-compose.yml -f docker-compose.egress.yml \
  --profile enterprise-full up -d --build
```
لـ`egypt_sovereign` بدّل قيمة `EGRESS_MODE=egypt_sovereign`. لا تُرفق `docker-compose.egress.yml` أبداً في وضع `air_gapped`.

### 1.5 تفعيل مصادقة Redis الاختيارية
تعمل `redis` افتراضياً داخل شبكة `internal: true` دون كلمة مرور. إذا اشترطت سياسة المؤسسة كلمة مرور لـRedis:
- مرّر `--requirepass` لخدمة `redis` عبر override محلي من مخزن الأسرار (دون كتابة كلمة المرور في Git).
- اضبط `REDIS_URL=redis://:<URL_ENCODED_PASSWORD>@redis:6379/0` (أو `redis://<USER>:<URL_ENCODED_PASSWORD>@redis:6379/0` مع Redis ACL).
- يدعم `backend/common/redis_client.py` مصادقة `AUTH` (بصيغتيها) و`SELECT` وإعادة الاشتراك التلقائي في Pub/Sub مع إعادة المصادقة بعد انقطاع الاتصال (مُثبت باختبارات `backend/tests/security/test_redis_client.py`).

---

## 2. تطبيق الترحيلات التسلسلية (`001` إلى `008`) على بيئة قائمة

على قاعدة جديدة فارغة، يركّب `docker-compose.yml` الملفات `infra/postgres/00_enterprise_databases.sql` و`contracts/db_schema.sql` والترحيلات `001`–`008` تلقائياً داخل `/docker-entrypoint-initdb.d/`.

على **بيئة قائمة مسبقاً** (مع أخذ نسخة احتياطية أولاً وفق القسم 3):
```bash
# 1) ضمان وجود قاعدتي keycloak وlangfuse (idempotent)
bash scripts/ensure_enterprise_databases.sh

# 2) تطبيق جميع الترحيلات بالترتيب مع التوقف عند أول خطأ (idempotent)
for f in infra/migrations/001_documents_external_id.sql \
         infra/migrations/002_chunks_768.sql \
         infra/migrations/003_documents_governance.sql \
         infra/migrations/004_reporting_views.sql \
         infra/migrations/005_budget_reservations.sql \
         infra/migrations/006_model_routes_and_hitl.sql \
         infra/migrations/007_ocr_and_retrieval_meta.sql \
         infra/migrations/008_conversations_messages_meta.sql; do
  echo "Applying $f ..."
  docker compose --env-file infra/.env --profile sovereign-lite exec -T postgres \
    sh -ec 'exec psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB"' < "$f"
done
```
جدول الترحيلات المرجعي:

| الملف | الغرض | متكرر (`idempotent`) |
|---|---|---|
| `001_documents_external_id.sql` | عمود `documents.external_id` وفهرسه الفريد | نعم |
| `002_chunks_768.sql` | جدول `chunks_768` (`vector(768)`) لـ`embeddinggemma-300m` | نعم |
| `003_documents_governance.sql` | حقول السريان والحاكمية (`effective_date`, `lifecycle`) | نعم |
| `004_reporting_views.sql` | عروض القراءة فقط لأداة `sql_ro` | نعم |
| `005_budget_reservations.sql` | جدولا `tenant_monthly_budgets` و`budget_reservations` بـTTL 5 دقائق | نعم |
| `006_model_routes_and_hitl.sql` | مسارات `SovereignEG` الدائمة + أعمدة استهلاك HITL (`consumed_at`, `consumed_by`) | نعم |
| `007_ocr_and_retrieval_meta.sql` | أعمدة `ocr_used`, `ocr_confidence`, `ocr_engine`, `quality_warnings` | نعم |
| `008_conversations_messages_meta.sql` | عمود `conversations.updated_at` وعمودا `messages.seq` و`messages.content_sha256` | نعم |

> **ملاحظة:** لا تُعدّل `contracts/db_schema.sql` أبداً؛ أي تطور مستقبلي يُضاف كملف ترحيل تسلسلي جديد `009_*.sql`.

---

## 3. النسخ الاحتياطي والاستعادة لـ PostgreSQL (`pg_dump` / `pg_restore`)

### 3.1 أخذ نسخة احتياطية كاملة (`custom format`) مع بصمة SHA-256
```bash
BACKUP_DIR="${BACKUP_DIR:-/var/backups/wosol}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "$BACKUP_DIR" && chmod 700 "$BACKUP_DIR"

# قاعدة المنصة الرئيسية (sovereign)
docker compose --env-file infra/.env --profile sovereign-lite exec -T postgres \
  sh -ec 'exec pg_dump -Fc --username "$POSTGRES_USER" --dbname "$POSTGRES_DB"' \
  > "${BACKUP_DIR}/sovereign-${STAMP}.dump"

# قواعد Enterprise (keycloak وlangfuse) إن كانت مفعّلة
for db in keycloak langfuse; do
  docker compose --env-file infra/.env --profile enterprise-full exec -T postgres \
    sh -ec "exec pg_dump -Fc --username \"\$POSTGRES_USER\" --dbname \"$db\"" \
    > "${BACKUP_DIR}/${db}-${STAMP}.dump"
done

sha256sum "${BACKUP_DIR}"/*-"${STAMP}".dump > "${BACKUP_DIR}/SHA256SUMS-${STAMP}"
chmod 600 "${BACKUP_DIR}"/*-"${STAMP}"*
```

### 3.2 التحقق والاستعادة (اختبر دائماً على قاعدة/حاوية معزولة أولاً)
```bash
# 1) التحقق من بصمة الملف
sha256sum -c "${BACKUP_DIR}/SHA256SUMS-${STAMP}"

# 2) استعادة تجريبية إلى قاعدة معزولة (مثال: sovereign_restore_check)
docker compose --env-file infra/.env --profile sovereign-lite exec -T postgres \
  sh -ec 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d postgres -c "DROP DATABASE IF EXISTS sovereign_restore_check; CREATE DATABASE sovereign_restore_check;"'

docker compose --env-file infra/.env --profile sovereign-lite exec -T postgres \
  sh -ec 'exec pg_restore --no-owner --no-privileges -U "$POSTGRES_USER" -d sovereign_restore_check' \
  < "${BACKUP_DIR}/sovereign-${STAMP}.dump"

# 3) فحص عدد الجداول وسلسلة التدقيق audit_log داخل القاعدة المستعادة
docker compose --env-file infra/.env --profile sovereign-lite exec -T postgres \
  sh -ec 'psql -U "$POSTGRES_USER" -d sovereign_restore_check -c "\dt" -c "SELECT count(*) AS audit_rows FROM audit_log;"'
```
ثم نفّذ فحص سلامة سلسلة التجزئة عبر `AuditRepo(DirectFactory(RESTORED_DSN)).verify_all_tenants()` (أو عبر `/v1/audit/verify` بعد التبديل) وتأكد أن `valid: true` و`first_broken_seq: null`.

### 3.3 نتيجة اختبار الاستعادة العملي الموثّقة (`WP-8`)
أُجري اختبار عملي كامل على حاوية PostgreSQL 16 مؤقتة ومعزولة (`pgvector/pgvector:pg16`، حُذفت فور الانتهاء دون لمس `sovereign` أو حاويات `sovereign-ai-*` الأصلية):
- طُبّق `contracts/db_schema.sql` والترحيلات `001` إلى `008` **مرتين متتاليتين**: `MIGRATIONS_PASS_1=OK(8)`, `MIGRATIONS_PASS_2=OK(8)`.
- أُنشئ مستأجر وسُجّلت 5 أحداث `audit_log` مترابطة بالسلسلة، ثم أُخذت نسخة `pg_dump -Fc` (`58576` بايت) واستُعيدت إلى قاعدة جديدة `sovereign_restored`.
- النتيجة الحرفية:
  ```text
  WP8_PG_BACKUP_RESTORE=migrations_001_008_twice=OK,tables=20,dump_bytes=58576,tenants=1,model_routes=0,audit_rows=5,audit_valid=True,entries_checked=5,first_broken_seq=None
  WP8_TEMP_PG_REMOVED=OK
  ```
  *(ملاحظة صدق: `model_routes=0` متوقّعة على قاعدة اختبار فارغة بلا صف مزوّد في `llm_providers`.)*

---

## 4. تدوير الأسرار ومفتاح التشفير الرئيسي `KEK`

راجع الإجراء التفصيلي في [`docs/SECRETS_AND_KEK_ROTATION.md`](SECRETS_AND_KEK_ROTATION.md). الخطوات الإلزامية بالترتيب:

1. **نسخة احتياطية معتمدة أولاً:** نفّذ القسم `3.1` واحتفظ ببصمة `SHA256SUMS` خارج المستودع.
2. **نافذة صيانة:** أوقف/احصر كتابات التطبيق إلى جدول `llm_providers` (دون حذف أي volume).
3. **لا تغيّر `PROVIDER_KEY_ENC_KEY` في `infra/.env` قبل نجاح التدوير.**
4. **تشغيل جاف `--dry-run` أولاً** (أدخل القيم عبر مطالبات مخفية أو مخزن الأسرار — لا تكتبها في command line أو سجل shell):
   ```bash
   set -a; . infra/.env; set +a
   read -r -s -p 'KEK_OLD (base64): ' KEK_OLD; printf '\n'; export KEK_OLD
   read -r -s -p 'KEK_NEW (base64): ' KEK_NEW; printf '\n'; export KEK_NEW
   read -r -s -p 'DATABASE_DSN للقاعدة المستهدفة: ' DATABASE_DSN; printf '\n'; export DATABASE_DSN

   python3 scripts/rotate_kek.py --dry-run
   ```
   يتأكد السكربت من فك التشفير بـ`KEK_OLD` مع AAD (`slug`, `tenant_id`) وإعادة التشفير/التحقق بـ`KEK_NEW` دون إصدار أي `UPDATE`.
5. **التنفيذ الذرّي داخل معاملة واحدة (`FOR UPDATE`):**
   ```bash
   python3 scripts/rotate_kek.py
   unset KEK_OLD KEK_NEW DATABASE_DSN
   ```
   أي صف تالف أو مفتاح قديم خاطئ يسبّب `ROLLBACK` كاملاً دون طباعة أي قيمة سرية.
6. **تحديث المخزن وإعادة الإقلاع:** حدّث `PROVIDER_KEY_ENC_KEY` إلى `KEK_NEW` في `infra/.env`/مخزن الأسرار، ثم أعد تشغيل خدمة `api` وتحقق من فحص اتصال المزوّدين عبر `/v1/admin/providers`. احتفظ بـ`KEK_OLD` في خزنة معزولة حتى اكتمال التحقق التشغيلي.
7. **تدوير بقية الأسرار:** بدّل كلمات مرور `POSTGRES_PASSWORD` و`KC_ADMIN_PASSWORD` ومفاتيح Langfuse وشهادات TLS (`infra/certs/server.{crt,key}`) كلٌ ضمن نافذة الصيانة المعتمدة.

---

## 5. استكشاف أعطال الخدمات السبع (`enterprise-full`)

| الخدمة | فحص الصحة السريع | أكثر الأعطال شيوعاً | الإجراء |
|---|---|---|---|
| `postgres` | `pg_isready -h 127.0.0.1 -U $POSTGRES_USER -d $POSTGRES_DB` | نقص قاعدتي `keycloak`/`langfuse` على volume قائم، أو فشل ترحيل | شغّل `bash scripts/ensure_enterprise_databases.sh` وتابع `docker compose logs postgres` ثم أعد تطبيق `001`–`008` مع `ON_ERROR_STOP=1`. |
| `redis` | `redis-cli ping` | سقوط Redis يوقف محدِّد المعدل (`fail_open=False`) ومزامنة Pub/Sub | افحص `docker compose logs redis` والذاكرة (`maxmemory 256mb`)؛ تأكد من مطابقة `REDIS_URL` إن فُعّل `requirepass`. |
| `keycloak` | `exec 3<>/dev/tcp/127.0.0.1/9000` داخل الحاوية | رفض الإقلاع عند استخدام `realm-dev.json` في الإنتاج، أو كلمة مرور ضعيفة، أو طول بدء migrations | استخدم `realm-prod.json`، وكلمة مرور قوية في `KC_ADMIN_PASSWORD`، وتأكد من `KEYCLOAK_PUBLIC_URL=https://<host>:<port>/auth`. |
| `langfuse` | `http://127.0.0.1:3000/api/public/health` (loopback مضيف `3001`) | غياب `NEXTAUTH_SECRET`/`SALT`/`ENCRYPTION_KEY` أو بطء ترحيل القاعدة النظيفة | ولّد مفاتيح مستقلة في `infra/.env`؛ غياب مفاتيح API (`LANGFUSE_PUBLIC_KEY`/`SECRET_KEY`) يُعطّل tracer بأمان دون إسقاط `api`. |
| `api` | `curl -sf http://127.0.0.1:8420/healthz` | خروج `exit 78` من `security_boot`، أو `EMBEDDING_MODEL_MISMATCH`، أو رفض `X-Demo-User` في الإنتاج | راجع `docker compose logs api`؛ اضبط `OIDC_ISSUER` ومفاتيح الإنتاج؛ لا تخلط فهرس 768 مع 1024. |
| `frontend` | `wget -qO- http://127.0.0.1/ >/dev/null` | «تعذّر الاتصال بالخادم» أو رفض CORS | تأكد من `API_INTERNAL_URL=http://api:8420` وإضافة أصل الواجهة صراحةً إلى `CORS_ORIGINS` (ممنوع `*`). |
| `nginx` | `docker compose exec nginx nginx -t` و`curl -k https://127.0.0.1:8443/healthz` | فقدان `infra/certs/server.{crt,key}` أو فشل نشر المنفذ `443` أو انقطاع بث `SSE` بـ`504` | تأكد من وجود الشهادة والمفتاح بصلاحية `600` ومن ارتباط `nginx` بشبكة `edge` (`validate_compose.py`)، وتأكد من بقاء `proxy_read_timeout` (`150s`) أعلى من `CHAT_TIMEOUT_S` (حد أقصى `120s`) مع `proxy_buffering off` على `/api/v1/chat/stream`، وراجع `docs/EDGE_NGINX_TLS.md`. |

---

## 6. حدود جدار الحماية لقائمة مضيفي الخروج (`Egress Allowlist`)

راجع السياسة الكاملة في [`docs/EGRESS_ALLOWLIST.md`](EGRESS_ALLOWLIST.md).

- **قاعدة أساسية:** شبكة `docker` من نوع `bridge` لا تفرض ACL بحسب `FQDN` أو المنفذ؛ لذلك في وضعَي `restricted` و`egypt_sovereign` **يجب** ربط شبكة `wosol-egress` الخارجية بجدار ناري مؤسسي/بوابة خروج تطبّق:
  1. سياسة **الرفض الافتراضي (Default Deny)** لكل حركة خروج من شبكة `wosol-egress`.
  2. السماح بـ`TCP/443` فقط إلى العناوين المحلولة من القائمة المعتمدة في `EGRESS_ALLOWLIST` (الافتراضي: `api.openai.com`, `api.anthropic.com`, `api.mistral.ai`, `generativelanguage.googleapis.com`).
  3. حظر `wildcards` وعناوين `IP` الصريحة و`URLs` والمنافذ المخصصة داخل `EGRESS_ALLOWLIST`.
  4. معالجة تغيّر `DNS` و`IPv4/IPv6` عبر محلل DNS مؤسسي معتمد.
  5. إبقاء `postgres` و`redis` و`keycloak` و`langfuse` و`frontend` و`nginx` وخدمات GPU خارج شبكة `egress` تماماً (`api` وحدها ترتبط بها في `docker-compose.egress.yml`).
- **الفحص الدوري:**
  ```bash
  # في air_gapped (لا يُتوقع نجاح أي اتصال عام)
  python3 security/zero_egress.py --mode air_gapped
  # في restricted أو egypt_sovereign (داخل حاوية api على الشبكة المقيدة)
  python3 security/zero_egress.py --mode restricted
  ```
- **تنبيه صدق:** يثبت `zero_egress.py` عدم تجاوز أهداف الفحص لقائمة المضيفين و`TCP/443`؛ لكن إثبات منع وجهة غير مصرح بها يعتمد على جدار الحماية الخارجي للشبكة لا على Docker وحده.

---

## 7. التنبيهات السيادية والتشغيلية لنماذج `SovereignEG` (اعتماد `v1.1.0`)

> استناداً إلى نتائج البوابتين الحيتين (`semantic-eval` و`golden-live` في `d70048e`) ومطابقة المالك للوحة متابعة المزوّد `SovereignEG Console` بتاريخ `2026-12-20` (آخر 30 يوماً):

1. **حظر توجيه `rerank` إنتاجياً في وضع `egypt_sovereign` إلى `qwen3-reranker-8b`:**
   - أثبت الفحص الحي أن `BAAI/bge-reranker-v2-m3` يعيد `HTTP 400 model_not_found` لدى المزوّد، بينما يستجيب `qwen3-reranker-8b` (`HTTP 200`, `~0.0119 ج.م / 1K` فعلياً) لكنه **غير مسبوق ببادئة `SovereignEG/`**.
   - **قرار سيادي ملزم:** يُحظر توجيه خدمة إعادة الترتيب الإنتاجي لبيانات `egypt_sovereign` إلى `qwen3-reranker-8b` أو أي نموذج لا يحمل بادئة `SovereignEG/` دون **إقرار خطي من المزوّد بإقامة البيانات داخل جمهورية مصر العربية**.
   - **البديل المعتمد:** تفعيل **`reranker-local`** (`BAAI/bge-reranker-v2-m3`) محلياً تحت **`--profile gpu-local`** (معزول داخل `internal: true`).

2. **ضبط حد أدنى `max_tokens >= 1600` لنماذج الاستدلال (`SovereignEG/Qwen3.8-27B-FP8`):**
   - تستهلك سلسلة التفكير الداخلية للنماذج الاستدلالية جزءاً من ميزانية الإخراج؛ وقد تسبب ضبط `max_tokens=700` في ردود فارغة، بينما حقق `max_tokens=1600` نتيجة `provider_error_count=0` عبر `65` حالة حية.
   - اضبط دائماً **`max_tokens >= 1600`** عند تهيئة استدعاءات `chat_reasoning` لتفادي استنفاد الميزانية النصية قبل إخراج الرد النهائي.

3. **ضبط توقعات التكلفة والمطابقة المحاسبية (`CostModel` المحافظ):**
   - `SovereignEG/Qwen3.8-27B-FP8`: طابقت الفاتورة الفعلية (`6.52 ج.م` لـ`343` طلباً) تسعير «وصول» (`0.005` إدخال / `0.010` إخراج لكل 1K) مع وجود خصم Prompt Caching لدى المزوّد بنسبة `75%` (`0.00125 ج.م / 1K` للتوكنز المخزّنة). عدم احتساب خصم الكاش في `CostModel` حالياً **مقصود ومحافظ (`Fail-Closed`)** لضمان عدم تجاوز السقف المالي الفعلي.
   - `SovereignEG/embeddinggemma-300m`: بلغ المعدل الفعلي المستنتج `~0.000123 ج.م / 1K` (`0.0014 ج.م` لـ`11.4k` توكن) مقابل `0.0001` المسجل في ترحيل `006`؛ يُوصى بمعايرة تحفظية عند `0.000125 ج.م / 1K` في ترحيل لاحق (`v1.1.1`) دون تعديل `006` المطبّق.
